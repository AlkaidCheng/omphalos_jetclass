import errno
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import textwrap
import time
import types
import warnings
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from datetime import datetime, timezone
from functools import cached_property
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any, ClassVar, TypeVar

import awkward as ak
import pytest
from catalogue_edits import edited_catalogue
from delphes_records import write_delphes_file

import omphjc.file_lock as file_lock_module
import omphjc.tasks
from omphjc import __version__
from omphjc.comparison import Difference
from omphjc.config_paths import catalogue_path, config_dir, export_config
from omphjc.events.delphes_root import DelphesROOTFile
from omphjc.exceptions import (
    FileReadError,
    InvalidFileError,
    MissingFileError,
    UnreadableFileError,
)
from omphjc.file_lock import FileLock, LockingUnsupportedError
from omphjc.formats.file_content import FileContent
from omphjc.formats.json_file import JSONFile
from omphjc.formats.text_file import TextFile
from omphjc.heartbeat import HEARTBEAT_INTERVAL_SECONDS
from omphjc.jobs import (
    EVENTS_INPUT,
    EVENTS_OUTPUT,
    MAX_JOB_SEED,
    TASK_REGISTRY,
    AcceptedInput,
    Job,
    JobIdentity,
    ReplacedRunError,
    RunResult,
    RunStatus,
    SoftwareVersionWarning,
    Task,
    TaskFile,
    TaskIdentity,
    TaskInput,
    TaskLockedError,
    TaskRecord,
    TaskRegistry,
    TaskRun,
    TaskStatus,
    UpstreamInput,
    job_seed,
    run_option,
    unrecorded,
)
from omphjc.jobs.task import LOGS_DIR
from omphjc.jobs.task_lock import LOCK_FILE, TaskLock
from omphjc.jobs.task_record import timestamp
from omphjc.processes import ProcessSpec
from omphjc.programs import (
    ProgramError,
    ProgramSession,
    TerminationError,
    available_cores,
)
from omphjc.projects import (
    MCProduction,
    NotAProjectError,
    RecordFile,
)
from omphjc.safe_paths import BaseDirectories
from omphjc.schema import Replace
from omphjc.software import SoftwareNotFoundError
from omphjc.stages import GENERATE_STAGE, SHOWER_STAGE, SIMULATE_STAGE, Stage
from omphjc.stamps import (
    COMPACT_UTC_FORMAT,
    STAMP_FILE,
    SetAsideFolder,
    read_stamp,
)
from omphjc.tasks import (
    DelphesSimulation,
    GenerationTask,
    MadGraphGeneration,
    PythiaShower,
    ShowerTask,
)
from omphjc.tasks.delphes_simulation import DETECTOR_CARD_INPUT, SEEDED_CARD_OUTPUT
from omphjc.tasks.madgraph_generation import MADSPIN_CARD_INPUT, MODEL_INPUT
from omphjc.tools.delphes.card import (
    DetectorCard,
    ParticlesCard,
    particles_card_text,
)
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.config import MadGraphProcess
from omphjc.tools.madgraph.lhe_file import LHEFile
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.process import model_directory
from omphjc.tools.madgraph.run_card import RunCard
from omphjc.tools.madgraph.slha_card import ParamCard
from omphjc.tools.madgraph.ufo_model import UFOModel
from omphjc.tools.pythia.cmnd import PYTHIA_SEED_LIMIT, MatchingWarning, PythiaCmnd
from omphjc.tools.pythia.shower_statistics import ShowerStatistics

RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")

# The header of an event file of MadGraph, up to the end of its <init> block.
BANNER_PATH = Path(__file__).parent / "data" / "madgraph" / "TTBar_banner.txt"


TaskBody = Callable[[ProgramSession], RunResult]
_FakeT = TypeVar("_FakeT", bound="FakeTask")


X_STAGE = Stage("x")
Y_STAGE = Stage("y")
Z_STAGE = Stage("z")


def _as_given(value: Any, place: str) -> Any:
    """Return `value` as it is: the field holds a function, which no type reads."""
    return value


class FakeTask(Task):
    """A test task with given parameters and a function that makes its files.

    The record holds the parameters as they are given, and a task made from
    its record takes them back.
    """

    tool: ClassVar[str] = "fake"

    given_parameters: dict[str, Any] = unrecorded(default_factory=dict)
    body: TaskBody | None = unrecorded(default=None, converter=_as_given)

    @property
    def parameters(self) -> dict[str, Any]:
        return dict(self.given_parameters)

    @classmethod
    def from_record(cls: type[_FakeT], job: Job, record: TaskRecord) -> _FakeT:
        # The parameters are no fields of the class, so Task reads none of them.
        task = super().from_record(job, replace(record, given_parameters={}))
        return replace(task, given_parameters=record.parameters)

    def run_protocol(self, programs: ProgramSession) -> RunResult:
        assert self.body is not None
        return self.body(programs)


@TASK_REGISTRY.register
class FakeX(FakeTask):
    stage: ClassVar[Stage] = X_STAGE


@TASK_REGISTRY.register
class FakeY(FakeTask):
    stage: ClassVar[Stage] = Y_STAGE


@TASK_REGISTRY.register
class FakeZ(FakeTask):
    stage: ClassVar[Stage] = Z_STAGE


@TASK_REGISTRY.register
class OtherToolX(FakeTask):
    """A task of stage ``x`` whose untagged name is that of ``x-fake`` tagged ``tune-a``."""

    stage: ClassVar[Stage] = X_STAGE
    tool: ClassVar[str] = "fake-tune-a"


@TASK_REGISTRY.register
class FakeGeneration(FakeTask, GenerationTask):
    """A task of the generate stage, whose events the showers read."""

    def produces(self) -> dict[str, TaskFile]:
        return {EVENTS_OUTPUT: self._output(LHEFile, "events.lhe")}


@TASK_REGISTRY.register
class FakeShower(FakeTask):
    """A task of the shower stage, whose events the simulation tasks read."""

    stage: ClassVar[Stage] = SHOWER_STAGE

    def produces(self) -> dict[str, TaskFile]:
        return {EVENTS_OUTPUT: self._output(DelphesROOTFile, "events.dat")}


@TASK_REGISTRY.register
class FakeReader(FakeTask):
    """A task of stage ``x`` with two inputs, whose fingerprints a test gives."""

    stage: ClassVar[Stage] = X_STAGE
    tool: ClassVar[str] = "reader"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT),
        "pileup": UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT),
    }

    input_tasks: Mapping[str, str] = unrecorded(
        default_factory=lambda: {EVENTS_INPUT: "y-events", "pileup": "y-pileup"}
    )
    given_input_fingerprints: dict[str, str] = unrecorded(default_factory=dict)

    def prepare(self) -> None:
        """Give the simulated upstream outputs real paths for the cleanup check."""
        for source in self.inputs.values():
            source.path.parent.mkdir(parents=True, exist_ok=True)
            source.path.touch()

    @property
    def inputs(self) -> dict[str, TaskFile]:
        return {
            input_name: TaskFile(
                task=self.input_tasks[input_name],
                path=self.job.job_dir / self.input_tasks[input_name] / input_name,
                format=DelphesROOTFile,
                fingerprint=fingerprint,
                n_bytes=0,
                output=EVENTS_OUTPUT,
            )
            for input_name, fingerprint in self.given_input_fingerprints.items()
        }


TASK_X = TaskIdentity("x", "fake")
TASK_Y = TaskIdentity("y", "fake")
TASK_Z = TaskIdentity("z", "fake")
TASK_FAKE_SHOWER = TaskIdentity("shower", "fake")
TASK_READER = TaskIdentity("x", "reader")


def _task(job: Job, identity: TaskIdentity, **fields: Any) -> Task:
    """Return the task `identity` of `job`, made from the class registered for it."""
    return TASK_REGISTRY.get(identity)(job, tag=identity.tag, **fields)


def _generation_parameters(job: Job, n_events: int) -> dict[str, Any]:
    """Return the parameters of a generation of `job` with the catalogue's values."""
    config = job.spec.madgraph
    return {
        "n_events": n_events,
        "process": JSONFile.as_json_value(config.process),
        "uses_madspin": config.uses_madspin,
        "run_card": JSONFile.as_json_value(config.run_card),
    }


def _shower_parameters(
    job: Job, changes: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the parameters of a shower of `job` with the catalogue's settings."""
    return {"settings": {**job.spec.pythia.settings, **(changes or {})}}


def _run_task(
    job: Job,
    identity: TaskIdentity,
    parameters: dict[str, Any],
    body: TaskBody,
    **options: bool,
) -> TaskRecord:
    """Run the task `identity` of `job` with `parameters`.

    `body` makes the files of the task.
    """
    return _task(job, identity, given_parameters=parameters, body=body).run(**options)


def _status_detail_and_record(
    job: Job, identity: TaskIdentity
) -> tuple[TaskStatus, str, TaskRecord | None]:
    """Return the status of the task `identity` of `job`, its detail and its record."""
    task = _task(job, identity)
    record = task.record
    detail = "" if record is None else record.current_status()[1]
    return task.status, detail, record


def _record(
    identity: TaskIdentity,
    run_options: dict[str, Any],
    *fields: Any,
    **named_fields: Any,
) -> TaskRecord:
    """Make a record for job 1 of HToBB with no default input paths unless given."""
    run_options = {"input_defaults": {}, **run_options}
    return TaskRecord(
        "HToBB", 1, 10_000_001, identity, run_options, *fields, **named_fields
    )


_STARTED = "2026-10-23T01:00:00+00:00"


def _run(status: str, **fields: Any) -> TaskRun:
    """Return a run with `status` and `fields`.

    The ID, the start and the host are placeholders unless `fields` gives
    them, and the heartbeat interval is the default.
    """
    placeholders = {
        "run_id": "r1",
        "started": _STARTED,
        "host": "h",
        "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "omphjc_version": "0.1.0",
    }
    return TaskRun(status=RunStatus(status), **{**placeholders, **fields})


def test_job_seed_is_the_process_offset_plus_the_job_number(
    specs: Mapping[str, ProcessSpec],
) -> None:
    assert job_seed(specs["HToBB"], 7) == 10000007
    assert job_seed(specs["HToCC"], 7) == 20000007
    assert job_seed(specs["TTBar"], 1) == 1
    with pytest.raises(ValueError, match="job_id"):
        job_seed(specs["HToBB"], 0)
    assert job_seed(specs["TTBar"], MAX_JOB_SEED) == MAX_JOB_SEED
    message = (
        "Seed 900000001 is larger than 900000000, the largest seed of a job. Use a "
        "smaller job ID."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        job_seed(specs["TTBar"], MAX_JOB_SEED + 1)


def test_the_largest_job_seed_is_the_largest_that_pythia_accepts() -> None:
    assert MAX_JOB_SEED == PYTHIA_SEED_LIMIT


def test_a_task_identity_names_the_task_and_its_command() -> None:
    assert [stage.name for stage in (GENERATE_STAGE, SHOWER_STAGE, SIMULATE_STAGE)] == [
        "generate",
        "shower",
        "simulate",
    ]
    untagged = TaskIdentity("shower", "pythia")
    assert (untagged.name, untagged.command) == (
        "shower-pythia",
        "omphjc shower pythia",
    )
    tagged = TaskIdentity("shower", "pythia", "tune-a")
    assert (tagged.name, tagged.command) == (
        "shower-pythia-tune-a",
        "omphjc shower pythia --tag tune-a",
    )
    assert tagged != untagged and TaskIdentity("shower", "pythia") == untagged


@pytest.mark.parametrize(
    ("parts", "what"),
    [
        (("../x", "fake"), "stage name"),
        (("x", "a/b"), "tool name"),
        (("x", "fake", ""), "tag"),
        (("x", "fake", ".."), "tag"),
    ],
)
def test_a_task_identity_refuses_a_part_that_is_not_a_plain_name(
    parts: tuple[str, ...], what: str
) -> None:
    with pytest.raises(ValueError, match=f"^Invalid {what} "):
        TaskIdentity(*parts)


def test_a_job_has_a_directory_per_process_and_number(
    tmp_path: Path, production: MCProduction
) -> None:
    job = production.job("HToBB", 7)
    assert job.project == production
    assert job.job_dir == tmp_path.resolve() / "HToBB" / "job_7"
    assert job.task_dir(TASK_X) == job.job_dir / "x-fake"
    assert (
        job.relative_path(job.job_dir / "generate-madgraph" / "x.log")
        == "generate-madgraph/x.log"
    )
    assert job.seed == 10000007
    assert job.identity_path == job.job_dir / "job.json"
    assert job.identity == JobIdentity(process="HToBB", job_id=7, seed=10000007)
    assert job.tasks() == []
    assert not job.job_dir.exists()
    with pytest.raises(ValueError, match="job_id"):
        production.job("HToBB", 0)


def test_the_shower_and_the_simulation_list_their_outputs_as_artifacts(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    assert PythiaShower(job).artifacts == (
        "events.lhe",
        "particles.root",
        "pythia.cmnd",
        "particles_card.tcl",
    )
    assert DelphesSimulation(job).artifacts == ("delphes.root", "delphes_card.tcl")


def test_a_generation_with_any_model_clears_the_folder_of_the_model_copy(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    for model in ("heft", "sm-no_masses"):
        assert MadGraphGeneration(
            job,
            n_events=10,
            process=replace(job.spec.madgraph.process, model=model),
        ).artifacts == (
            "process",
            "process.mg5",
            "launch.mg5",
            "models",
        )


def test_no_task_writes_under_a_name_that_the_jobs_layer_uses(
    production: MCProduction,
) -> None:
    plain, with_madspin = production.job("HToBB", 1), production.job("TTBar", 1)
    tasks = [
        MadGraphGeneration(plain, n_events=10),
        MadGraphGeneration(with_madspin, n_events=10),
        PythiaShower(plain),
        DelphesSimulation(plain),
    ]
    assert {type(task) for task in tasks} == {
        task_class
        for task_class in vars(omphjc.tasks).values()
        if task_class in TASK_REGISTRY.classes()
    }
    for task in tasks:
        task._validate_own_names()


def test_a_task_names_the_directories_that_its_record_is_relative_to(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X)
    assert task.base_dirs == BaseDirectories(
        {
            "project": production.project_dir,
            "job": job.job_dir,
            "task": job.job_dir / "x-fake",
        }
    )
    assert task.base_dirs is task.base_dirs

    class CachingTask(FakeX):
        """A task whose record may name a cache beside its project."""

        @cached_property
        def base_dirs(self) -> BaseDirectories:
            return super().base_dirs.with_dir("cache", production.project_dir.parent)

    caching = CachingTask(job)
    assert caching.base_dirs.names == ("project", "job", "task", "cache")
    assert caching.base_dirs.relative_path(caching.task_dir / "out") == (
        "task",
        Path("out"),
    )


def test_a_task_refuses_a_record_that_names_a_base_it_does_not_have(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    record_path = _task(job, TASK_X).record_path
    edited = json.loads(record_path.read_text())
    edited["result"]["outputs"]["out"]["base"] = "scratch"
    record_path.write_text(json.dumps(edited))
    assert job.get_task_record("x-fake").outputs["out"].base == "scratch"
    refusal = (
        f'{record_path} cannot be read by the task "x-fake": there is no base '
        'directory named "scratch", only "project", "job" and "task".\nThe file '
        "was changed after omphjc wrote it"
    )
    with pytest.raises(FileReadError, match=f"^{re.escape(refusal)}"):
        _ = _task(job, TASK_X).record


def test_a_task_record_round_trips_through_json(tmp_path: Path) -> None:
    record = _record(
        TASK_X,
        run_options={"timeout_seconds": 30.0},
        given_parameters={"n_events": 10},
        inputs={
            "events": TaskFile(
                task="generate-fake",
                path=Path("generate-fake/events.lhe"),
                fingerprint="lhe-v1:def",
                n_bytes=5,
                base="job",
                output="events",
            ),
            "card": TaskFile(
                task=None,
                path=Path("config/delphes/card.tcl"),
                fingerprint="delphes_card-v1:abc",
                n_bytes=4,
                base="project",
            ),
        },
        accepted={"events": AcceptedInput("lhe-v1:ghi", "t")},
        runs=(_run("done", finished="u"),),
        result=RunResult(
            outputs={
                EVENTS_OUTPUT: TaskFile(
                    task="x-fake",
                    path=Path("out"),
                    fingerprint="lhe-v1:abc",
                    n_bytes=7,
                    base="task",
                    output=EVENTS_OUTPUT,
                ),
                "summary": TaskFile(
                    task="x-fake",
                    path=Path("x-fake/summary.txt"),
                    fingerprint="text-v1:abc",
                    n_bytes=3,
                    base="job",
                    output="summary",
                ),
            },
            metadata={"n_events": 10, "version": "1.0"},
        ),
    )
    path = tmp_path / "x-fake" / "task.json"
    path.parent.mkdir()
    record.write(path)
    written = json.loads(path.read_text())
    assert written["schema"] == 18
    assert (written["process"], written["job_id"]) == ("HToBB", 1)
    assert written["identity"] == {"stage": "x", "tool": "fake", "tag": None}
    assert written["run_options"] == {"input_defaults": {}, "timeout_seconds": 30.0}
    assert written["parameters"] == {"given": {"n_events": 10}, "derived": {}}
    assert written["inputs"] == {
        "events": {
            "task": "generate-fake",
            "output": "events",
            "base": "job",
            "path": "generate-fake/events.lhe",
            "n_bytes": 5,
            "fingerprint": "lhe-v1:def",
        },
        "card": {
            "task": None,
            "output": None,
            "base": "project",
            "path": "config/delphes/card.tcl",
            "n_bytes": 4,
            "fingerprint": "delphes_card-v1:abc",
        },
    }
    assert written["accepted"] == {
        "events": {"fingerprint": "lhe-v1:ghi", "accepted_at": "t"}
    }
    assert written["runs"] == [
        {
            "run_id": "r1",
            "status": "done",
            "started": _STARTED,
            "host": "h",
            "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
            "omphjc_version": "0.1.0",
            "software": {},
            "finished": "u",
            "usage": {},
            "set_aside": None,
            "message": None,
        }
    ]
    assert written["result"] == {
        "outputs": {
            "events": {
                "base": "task",
                "path": "out",
                "n_bytes": 7,
                "fingerprint": "lhe-v1:abc",
            },
            "summary": {
                "base": "job",
                "path": "x-fake/summary.txt",
                "n_bytes": 3,
                "fingerprint": "text-v1:abc",
            },
        },
        "metadata": {"n_events": 10, "version": "1.0"},
    }
    assert TaskRecord.read(path) == record
    job_dir = tmp_path / "HToBB" / "job_1"
    base_dirs = BaseDirectories(
        {"project": tmp_path, "job": job_dir, "task": job_dir / "x-fake"}
    )
    resolved = record.resolved(base_dirs)
    assert {name: output.path for name, output in resolved.outputs.items()} == {
        "events": job_dir / "x-fake" / "out",
        "summary": job_dir / "x-fake" / "summary.txt",
    }
    assert {name: file.path for name, file in resolved.inputs.items()} == {
        "events": job_dir / "generate-fake" / "events.lhe",
        "card": tmp_path / "config" / "delphes" / "card.tcl",
    }
    relative = resolved.relative_to(base_dirs)
    assert relative.resolved(base_dirs) == resolved
    assert relative.inputs == record.inputs
    summary = relative.outputs["summary"]
    assert (summary.base, summary.path) == ("task", Path("summary.txt"))
    events = written["result"]["outputs"]["events"]
    del events["fingerprint"]
    path.write_text(json.dumps(written))
    with pytest.raises(ValueError, match="has invalid content: 'fingerprint'"):
        TaskRecord.read(path)
    events["fingerprint"] = "lhe-v1:abc"
    del written["result"]["outputs"]["summary"]["n_bytes"]
    path.write_text(json.dumps(written))
    with pytest.raises(ValueError, match="has invalid content: 'n_bytes'"):
        TaskRecord.read(path)
    written["result"]["outputs"]["summary"]["n_bytes"] = 3
    written["runs"][0]["heartbeat_seconds"] = "1800"
    path.write_text(json.dumps(written))
    interval = "has invalid content: `heartbeat_seconds` must be a number, got '1800'"
    with pytest.raises(ValueError, match=interval):
        TaskRecord.read(path)
    written["runs"][0]["heartbeat_seconds"] = 0
    path.write_text(json.dumps(written))
    interval = "has invalid content: `heartbeat_seconds` must be positive, got 0"
    with pytest.raises(ValueError, match=interval):
        TaskRecord.read(path)
    written["runs"][0]["heartbeat_seconds"] = 10**400
    path.write_text(json.dumps(written))
    interval = (
        "has invalid content: `heartbeat_seconds` must be finite, got an integer "
        "too large for a float"
    )
    with pytest.raises(ValueError, match=interval):
        TaskRecord.read(path)
    written["runs"][0]["heartbeat_seconds"] = 1800
    found = {"kind": "program", "name": "mg5_aMC", "status": "found"}
    for key, value, problem in [
        ("omphjc_version", None, "`omphjc_version` must be a string, got None"),
        ("software", None, "`software` must be a mapping, got None"),
        ("software", {"madgraph": "mg5_aMC"}, "`software.madgraph` must be a mapping"),
        (
            "software",
            {"madgraph": {}},
            "`software.madgraph` lacks the required keys `kind`, `name` and `status`",
        ),
        (
            "software",
            {"madgraph": {**found, "status": "missing", "versions": {"x": "1"}}},
            'the record of "mg5_aMC", which is missing, must have no path and no '
            "versions",
        ),
        (
            "software",
            {"madgraph": {**found, "status": "lost"}},
            "`software.madgraph.status` must be 'found', 'missing' or 'unreadable', "
            "got 'lost'",
        ),
        (
            "software",
            {"madgraph": {**found, "path": []}},
            "`software.madgraph.path` must be a string, got []",
        ),
        (
            "software",
            {"madgraph": {**found, "versions": {"MadGraph5_aMC@NLO": 3.8}}},
            '`software.madgraph.versions."MadGraph5_aMC@NLO"` must be a string, got 3.8',
        ),
    ]:
        run = dict(written["runs"][0])
        written["runs"][0][key] = value
        path.write_text(json.dumps(written))
        with pytest.raises(InvalidFileError, match=re.escape(problem)):
            TaskRecord.read(path)
        written["runs"][0] = run
    # A version that PEP 440 cannot read is kept as it was written.
    written["runs"][0]["software"] = {
        "madgraph": {**found, "versions": {"MadGraph5_aMC@NLO": "development-build"}}
    }
    path.write_text(json.dumps(written))
    software = TaskRecord.read(path).latest_run.software
    assert software["madgraph"].versions == {"MadGraph5_aMC@NLO": "development-build"}
    del written["runs"][0]["software"]
    path.write_text(json.dumps(written))
    with pytest.raises(InvalidFileError, match="has invalid content: 'software'"):
        TaskRecord.read(path)
    written["runs"][0] = run
    path.write_text('{"schema": 99}')
    with pytest.raises(ValueError, match="schema 99; .* reads schema 18"):
        TaskRecord.read(path)
    path.write_text('{"status": "done"}')
    with pytest.raises(ValueError, match="no schema"):
        TaskRecord.read(path)
    path.write_text("not json")
    with pytest.raises(FileReadError, match="task.json is not a valid JSON file"):
        TaskRecord.read(path)


def test_a_run_records_its_end_and_keeps_its_start() -> None:
    run = replace(TaskRun.started_now(60.0), set_aside="s")
    usage = {"wall_seconds": 1.0}
    failed = run.ended_now(RunStatus.FAILED, usage=usage, message="boom")
    kept = (failed.run_id, failed.started, failed.host, failed.heartbeat_seconds)
    assert kept == (run.run_id, run.started, run.host, 60.0)
    assert failed.set_aside == "s"
    assert (failed.status, failed.message, failed.usage) == (
        RunStatus.FAILED,
        "boom",
        usage,
    )
    assert failed.finished is not None
    done = run.ended_now(RunStatus.DONE, usage=usage)
    assert (done.message, done.usage, done.set_aside) == (None, usage, "s")


def test_a_record_ends_its_latest_run_as_failed_or_interrupted() -> None:
    earlier_run = _run("failed", message="boom")
    record = _record(
        TASK_X, run_options={}, given_parameters={}, runs=(earlier_run, _run("running"))
    )
    usage = {"wall_seconds": 1.0}
    for status in (RunStatus.FAILED, RunStatus.INTERRUPTED):
        ended = record.ended(status, "stopped", usage=usage)
        assert ended.runs[0] == earlier_run
        assert ended.latest_run == replace(
            record.latest_run,
            status=status,
            finished=ended.latest_run.finished,
            usage=usage,
            message="stopped",
        )
        assert ended.latest_run.finished is not None
    for status in (RunStatus.RUNNING, RunStatus.DONE):
        with pytest.raises(ValueError, match="'failed' or 'interrupted', got"):
            record.ended(status, "stopped", usage=usage)


def test_a_rerun_records_what_it_runs_with_and_ends_a_run_left_running(
    tmp_path: Path,
) -> None:
    left_running = _run("running")
    record = _record(
        TASK_X, run_options={"cores": 1}, given_parameters={}, runs=(left_running,)
    )
    inputs = {"events": TaskFile("y-fake", tmp_path / "events.lhe")}
    rerun = record.rerun(
        given_parameters={"cuts": {"pt": 20}},
        derived_parameters={"cuts": {"eta": 2.5}},
        run_options={"cores": 4},
        inputs=inputs,
        heartbeat_seconds=60.0,
    )
    assert (rerun.run_options, rerun.inputs) == ({"cores": 4}, inputs)
    assert rerun.parameters == {"cuts": {"eta": 2.5, "pt": 20}}
    assert rerun.latest_run.heartbeat_seconds == 60.0
    assert rerun.runs[0] == replace(
        left_running,
        status=RunStatus.INTERRUPTED,
        message="still recorded as running when the next run started",
    )
    assert rerun.latest_run.status is RunStatus.RUNNING
    assert rerun.latest_run.run_id != left_running.run_id


def test_a_task_record_needs_a_run_and_a_result_that_fits_its_status(
    tmp_path: Path,
) -> None:
    done = _run("done")
    with pytest.raises(ValueError, match="the record lists no run"):
        _record(TASK_X, run_options={}, given_parameters={}, runs=())
    no_result = (
        "the latest run is 'done', so the record should hold the result of that "
        "run, but it holds none"
    )
    with pytest.raises(ValueError, match=no_result):
        _record(TASK_X, run_options={}, given_parameters={}, runs=(done,))
    failed = _run("failed", message="boom")
    with pytest.raises(ValueError, match="should hold no result, but it holds one"):
        _record(
            TASK_X,
            run_options={},
            given_parameters={},
            runs=(failed,),
            result=RunResult(),
        )
    unknown_status = (
        "^the status of a run must be 'running', 'done', 'failed' or 'interrupted', "
        "got 'paused'$"
    )
    with pytest.raises(ValueError, match=unknown_status):
        TaskRun.from_record({**asdict(done), "status": "paused"})
    path = tmp_path / "x-fake" / "task.json"
    path.parent.mkdir()
    _record(
        TASK_X, run_options={}, given_parameters={}, runs=(done,), result=RunResult()
    ).write(path)
    without_runs = json.loads(path.read_text())
    del without_runs["runs"]
    path.write_text(json.dumps(without_runs))
    with pytest.raises(FileReadError) as refusal:
        TaskRecord.read(path)
    assert refusal.value.path == path
    assert str(refusal.value) == (
        f"{path} has invalid content: the record lists no run, and a task record "
        "lists at least the run that made it.\n"
        "The file was changed after omphjc wrote it, or another version of omphjc "
        "wrote it. Restore the file, or remove it and run the task again."
    )


def test_a_task_record_whose_file_has_no_fingerprint_is_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "x-fake" / "task.json"
    path.parent.mkdir()
    output_path = Path("out.txt")
    output = replace(
        _recorded(TASK_X, "out", output_path, 4, "text-v1:abc"), base="task"
    )
    _record(
        TASK_X,
        run_options={},
        given_parameters={},
        runs=(_run("done"),),
        result=RunResult(outputs={"out": output}),
    ).write(path)
    edited = json.loads(path.read_text())
    edited["result"]["outputs"]["out"]["fingerprint"] = None
    path.write_text(json.dumps(edited))
    with pytest.raises(FileReadError) as refusal:
        TaskRecord.read(path)
    assert str(refusal.value) == (
        f"{path} has invalid content: the record of {output_path} must hold a "
        'fingerprint such as "lhe-v1:<hash>", got None.\n'
        "The file was changed after omphjc wrote it, or another version of omphjc "
        "wrote it. Restore the file, or remove it and run the task again."
    )


@pytest.mark.parametrize(
    "field_path",
    [
        ("run_options",),
        ("parameters",),
        ("inputs",),
        ("accepted",),
        ("result", "outputs"),
        ("result", "metadata"),
    ],
)
def test_a_task_record_whose_field_is_not_a_json_object_is_refused(
    tmp_path: Path, field_path: tuple[str, ...]
) -> None:
    path = tmp_path / "x-fake" / "task.json"
    path.parent.mkdir()
    _record(
        TASK_X,
        run_options={},
        given_parameters={},
        runs=(_run("done"),),
        result=RunResult(),
    ).write(path)
    edited = json.loads(path.read_text())
    *parent_keys, field_name = field_path
    parent = edited
    for key in parent_keys:
        parent = parent[key]
    parent[field_name] = []
    path.write_text(json.dumps(edited))
    place = ".".join(field_path)
    message = f"has invalid content: `{place}` must be a mapping, got []"
    with pytest.raises(FileReadError, match=re.escape(message)):
        TaskRecord.read(path)


def test_a_record_gives_its_outputs_only_when_its_latest_run_is_done(
    tmp_path: Path,
) -> None:
    events = _recorded(TASK_X, EVENTS_OUTPUT, tmp_path / "e.lhe", 7, "lhe-v1:abc")
    done = _record(
        TASK_X,
        run_options={},
        given_parameters={},
        runs=(_run("done"),),
        result=RunResult(outputs={EVENTS_OUTPUT: events}, metadata={"n": 1}),
    )
    assert done.outputs == {EVENTS_OUTPUT: events} and done.metadata == {"n": 1}
    assert done.is_done
    failed = _record(TASK_X, {}, {}, (_run("failed", message="boom"),))
    assert not failed.is_done
    refusal = "The task record has no result: its latest run has status 'failed'"
    with pytest.raises(ValueError, match=re.escape(refusal)):
        _ = failed.outputs


def test_a_task_record_refuses_a_path_that_leaves_its_base(tmp_path: Path) -> None:
    path = tmp_path / "x-fake" / "task.json"
    path.parent.mkdir()
    output = replace(
        _recorded(TASK_X, "out", Path("out"), 0, "text-v1:abc"), base="task"
    )
    _record(
        TASK_X,
        run_options={},
        given_parameters={},
        runs=(_run("done"),),
        result=RunResult(outputs={"out": output}),
    ).write(path)
    edited = json.loads(path.read_text())
    edited["result"]["outputs"]["out"]["path"] = "../elsewhere/out"
    path.write_text(json.dumps(edited))
    with pytest.raises(FileReadError, match=r'path component "\.\."'):
        TaskRecord.read(path)


def _recorded(
    identity: TaskIdentity, output: str, path: Path, n_bytes: int, fingerprint: str
) -> TaskFile:
    """Return the output `output` of the task `identity` as its record holds it."""
    return TaskFile(
        task=identity.name,
        path=path,
        fingerprint=fingerprint,
        n_bytes=n_bytes,
        output=output,
    )


def _fingerprinted(
    task_name: str | None, output: str | None, path: Path, format: type[FileContent]
) -> TaskFile:
    """Return the file `path`, the output `output` of `task_name`, as a record holds it.

    The file is fingerprinted in `format`, and the record keeps no format. A file
    that no task made has neither a task nor an output.
    """
    task_file = TaskFile(task=task_name, path=path, format=format, output=output)
    return replace(task_file.fingerprinted(), format=None)


def _make_output(job: Job, identity: TaskIdentity = TASK_X) -> RunResult:
    directory = job.task_dir(identity)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "out.txt"
    output.write_text("made")
    return RunResult(
        outputs={"out": _recorded(identity, "out", output, len("made"), "text-v1:abc")},
        metadata={"n": 1},
    )


def test_a_stage_runs_once_and_its_result_is_kept(production: MCProduction) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {"n_events": 10}, body)
    assert len(calls) == 1
    assert record.is_done and record.latest_run.finished is not None
    assert len(record.runs) == 1
    assert record.parameters == {"n_events": 10}
    assert record.inputs == {}
    assert record.result == RunResult(
        outputs={
            "out": _recorded(
                TASK_X, "out", job.job_dir / "x-fake" / "out.txt", 4, "text-v1:abc"
            )
        },
        metadata={"n": 1},
    )
    assert _task(job, TASK_X).record == record
    written = json.loads(_task(job, TASK_X).record_path.read_text())
    assert written["result"]["outputs"]["out"] == {
        "base": "task",
        "path": "out.txt",
        "n_bytes": 4,
        "fingerprint": "text-v1:abc",
    }

    job = production.job("HToBB", 1)
    assert _status_detail_and_record(job, TASK_X) == (TaskStatus.DONE, "", record)
    assert _run_task(job, TASK_X, {"n_events": 10}, body) == record
    assert len(calls) == 1


def test_other_parameters_need_force_and_force_replaces(
    production: MCProduction,
) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {"n_events": 10}, body)
    job = production.job("HToBB", 1)
    with pytest.raises(ValueError) as refusal:
        _run_task(job, TASK_X, {"n_events": 20}, body)
    assert str(refusal.value) == (
        "The current parameters are inconsistent with those of the existing "
        f"x-fake task in {job.job_dir} (x-fake/task.json):\n"
        "  n_events: expected 10, got 20\n"
        "Rerun with the parameters the task ran with, or run this command again "
        "with --force to replace its result."
    )
    forced = _run_task(job, TASK_X, {"n_events": 20}, body, force=True)
    assert forced.parameters == {"n_events": 20}
    assert len(forced.runs) == 1
    assert len(calls) == 2


def test_a_refusal_names_only_the_parameters_that_differ(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    settings = {"Main:timesAllowErrors": 5, "Tune:pp": 14}
    _run_task(
        job,
        TASK_X,
        {"n_events": 10, "settings": settings},
        lambda *_: _make_output(job),
    )
    changed = {**settings, "Main:timesAllowErrors": 7, "Next:numberCount": 0}
    with pytest.raises(ValueError) as refusal:
        _run_task(
            job,
            TASK_X,
            {"n_events": 10, "settings": changed},
            lambda *_: _make_output(job),
        )
    assert str(refusal.value).splitlines()[1:-1] == [
        "  settings.Main:timesAllowErrors: expected 5, got 7",
        "  unexpected settings.Next:numberCount: 0",
    ]


def test_a_directory_in_the_place_of_a_task_record_stops_the_task_before_it_runs(
    production: MCProduction,
) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, given_parameters={}, body=body)
    task.record_path.mkdir(parents=True)
    message = f"{task.record_path} is a directory"
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        task.run()
    assert calls == []


def test_an_output_under_a_regular_file_is_missing(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    file_path = tmp_path / "notes.txt"
    file_path.write_text("x")
    output = replace(record.outputs["out"], path=file_path / "out.txt")
    moved = replace(record, result=replace(record.result, outputs={"out": output}))
    assert moved.current_status() == (
        TaskStatus.MISSING_OUTPUT,
        f"{output.path} is missing",
    )


def test_a_stage_with_missing_outputs_or_left_running_runs_again(
    production: MCProduction,
) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        result = _make_output(job)
        return replace(result, metadata={"n": len(calls)})

    job = production.job("HToBB", 1)
    assert _status_detail_and_record(job, TASK_X) == (TaskStatus.NOT_RUN, "", None)
    record = _run_task(job, TASK_X, {}, body)
    output_path = job.job_dir / "x-fake" / "out.txt"
    output_path.unlink()
    job = production.job("HToBB", 1)
    assert _status_detail_and_record(job, TASK_X) == (
        TaskStatus.MISSING_OUTPUT,
        f"{output_path} is missing",
        record,
    )
    rerun = _run_task(job, TASK_X, {}, body)
    assert len(calls) == 2
    assert [run.status for run in rerun.runs] == ["done", "done"]
    assert rerun.metadata == {"n": 2}

    started = timestamp()
    running = _record(TASK_X, {}, {}, (_run("running", started=started),))
    running.write(_task(job, TASK_X).record_path)
    job = production.job("HToBB", 1)
    assert _status_detail_and_record(job, TASK_X) == (
        TaskStatus.RUNNING,
        f"run r1 started {started} on h",
        running,
    )
    after_kill = _run_task(job, TASK_X, {}, body)
    assert [run.status for run in after_kill.runs] == [
        "interrupted",
        "done",
    ]
    assert after_kill.runs[0].finished is None
    assert after_kill.runs[0].message == (
        "still recorded as running when the next run started"
    )
    assert len(calls) == 3


def test_require_done_returns_the_record_or_says_which_stage_to_run(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    not_done = (
        "The x-fake task of .* has not run to completion; run omphjc x fake first"
    )
    with pytest.raises(ValueError, match=not_done):
        _task(job, TASK_X).require_done()
    record = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert _task(job, TASK_X).require_done() == record
    (job.job_dir / "x-fake" / "out.txt").unlink()
    with pytest.raises(ValueError, match=not_done):
        _task(job, TASK_X).require_done()


def test_a_done_task_gives_its_outputs_as_its_record_holds_them(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    not_done = "The shower-fake task of .* has not run to completion"
    with pytest.raises(ValueError, match=not_done):
        _task(job, TASK_FAKE_SHOWER).cached_outputs()
    events = _record_showered_events(job)
    assert _task(job, TASK_FAKE_SHOWER).cached_outputs() == {EVENTS_OUTPUT: events}


def test_a_stage_whose_output_has_another_size_is_refused_unless_forced(
    production: MCProduction,
) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {}, body)
    output_path = job.job_dir / "x-fake" / "out.txt"
    output_path.write_text("made and changed")
    job = production.job("HToBB", 1)
    detail = f"{output_path} holds 16 bytes, not the 4 the x-fake task recorded"
    assert _status_detail_and_record(job, TASK_X) == (
        TaskStatus.CHANGED,
        detail,
        record,
    )
    refused = re.escape(
        f"{detail}; run omphjc x fake with --force to regenerate the file"
    )
    with pytest.raises(ValueError, match=refused):
        _task(job, TASK_X).require_done()
    with pytest.raises(ValueError, match=refused):
        _run_task(job, TASK_X, {}, body)
    assert len(calls) == 1
    assert _run_task(job, TASK_X, {}, body, force=True).is_done
    assert len(calls) == 2
    assert _task(job, TASK_X).require_done().result.outputs["out"].n_bytes == 4


def test_an_output_of_another_size_is_reported_before_a_missing_one(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    first_path = job.task_dir(TASK_X) / "first.txt"
    second_path = job.task_dir(TASK_X) / "second.txt"

    def body(programs: ProgramSession) -> RunResult:
        job.task_dir(TASK_X).mkdir(parents=True, exist_ok=True)
        outputs = {}
        for name, path in (("first", first_path), ("second", second_path)):
            path.write_text("made")
            outputs[name] = _recorded(TASK_X, name, path, len("made"), "text-v1:abc")
        return RunResult(outputs=outputs)

    record = _run_task(job, TASK_X, {}, body)
    first_path.unlink()
    second_path.write_text("made and changed")
    assert _status_detail_and_record(job, TASK_X) == (
        TaskStatus.CHANGED,
        f"{second_path} holds 16 bytes, not the 4 the x-fake task recorded",
        record,
    )
    with pytest.raises(ValueError, match="with --force to regenerate the file"):
        _run_task(job, TASK_X, {}, body)


def test_a_failed_stage_is_recorded_raised_and_replaced_on_retry(
    production: MCProduction,
) -> None:
    def failing(programs: ProgramSession) -> RunResult:
        raise RuntimeError("boom")

    job = production.job("HToBB", 1)
    with pytest.raises(RuntimeError, match="boom"):
        _run_task(job, TASK_X, {"n_events": 10}, failing)
    record = _task(job, TASK_X).record
    assert record is not None
    assert (
        record.latest_run.status == "failed" and record.latest_run.finished is not None
    )
    assert record.parameters == {"n_events": 10} and record.result is None
    assert record.latest_run.message == "boom"

    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    rerun = _run_task(job, TASK_X, {"n_events": 10}, body)
    assert [run.status for run in rerun.runs] == ["failed", "done"]
    assert all(run.usage["wall_seconds"] >= 0 for run in rerun.runs)
    assert len(calls) == 1

    with pytest.raises(RuntimeError, match="boom"):
        _run_task(job, TASK_Y, {"n_events": 10}, failing)
    other = _run_task(job, TASK_Y, {"n_events": 20}, body)
    assert len(other.runs) == 1


def _fail(programs: ProgramSession) -> RunResult:
    raise RuntimeError("boom")


def test_each_run_has_an_id_that_begins_with_its_start_time(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(RuntimeError, match="boom"):
        _run_task(job, TASK_X, {}, _fail)
    record = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    first, second = record.runs
    assert first.run_id != second.run_id
    for run in record.runs:
        assert RUN_ID.fullmatch(run.run_id)
        start_time = datetime.fromisoformat(run.started)
        assert run.run_id.startswith(start_time.strftime(COMPACT_UTC_FORMAT))


def test_a_run_records_the_host_it_ran_on(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert record.latest_run.host == socket.gethostname()


def _write_log_then_stop(programs: ProgramSession) -> RunResult:
    programs.log_path.write_text("stopped")
    raise TerminationError("terminated by signal 15")


def _write_log(job: Job) -> TaskBody:
    """Return a body that writes its log and makes the output of `job`."""

    def body(programs: ProgramSession) -> RunResult:
        programs.log_path.write_text("finished")
        return _make_output(job)

    return body


def test_each_run_of_a_task_has_a_log_named_by_its_run_id(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(TerminationError):
        _run_task(job, TASK_X, {}, _write_log_then_stop)
    first, second = _run_task(job, TASK_X, {}, _write_log(job)).runs
    logs_dir = job.task_dir(TASK_X) / "logs"
    assert _task(job, TASK_X).log_path(first.run_id) == logs_dir / f"{first.run_id}.log"
    assert _task(job, TASK_X).log_path(first.run_id).read_text() == "stopped"
    assert _task(job, TASK_X).log_path(second.run_id).read_text() == "finished"
    assert {path.name for path in logs_dir.iterdir()} == {
        f"{first.run_id}.log",
        f"{second.run_id}.log",
    }
    assert _task(job, TASK_X).latest_log == logs_dir / f"{second.run_id}.log"


def test_a_task_states_its_identity_its_directory_and_its_record_path(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task = FakeX(job)
    assert (task.identity, task.name) == (TASK_X, "x-fake")
    assert task.task_dir == job.task_dir(TASK_X) == job.job_dir / "x-fake"
    assert task.record_path == job.job_dir / "x-fake" / "task.json"
    assert (task.record, task.status) == (None, TaskStatus.NOT_RUN)
    tagged = FakeX(job, tag="tune-a")
    assert tagged.identity == TaskIdentity("x", "fake", "tune-a")
    assert tagged.task_dir == job.job_dir / "x-fake-tune-a"
    with pytest.raises(ValueError, match='^Invalid tag "../elsewhere"'):
        _ = FakeX(job, tag="../elsewhere").identity
    with pytest.raises(ValueError, match='^Invalid tag "Large": use only lowercase'):
        _ = FakeX(job, tag="Large").identity
    named = 'Invalid task name "shower-fake-Large": use only lowercase'
    with pytest.raises(ValueError, match=f"^{named}"):
        FakeSimulation(job, upstream=["shower-fake-Large"])
    with pytest.raises(ValueError, match=f"^{named}"):
        FakeSimulation(job, input_tasks={EVENTS_INPUT: "shower-fake-Large"})
    assert not job.job_dir.exists()


def test_the_task_classes_state_their_stage_tool_and_input(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    tasks = [
        MadGraphGeneration(job, n_events=10),
        PythiaShower(job, upstream=["generate-madgraph"]),
        DelphesSimulation(job, upstream=["shower-pythia"]),
    ]
    assert [task.name for task in tasks] == [
        "generate-madgraph",
        "shower-pythia",
        "simulate-delphes",
    ]
    assert [task.stage for task in tasks] == [
        GENERATE_STAGE,
        SHOWER_STAGE,
        SIMULATE_STAGE,
    ]
    assert [TASK_REGISTRY.get(task.identity) for task in tasks] == [
        MadGraphGeneration,
        PythiaShower,
        DelphesSimulation,
    ]
    upstream_classes = [
        task_input.task
        for task in tasks
        for task_input in task.requires.values()
        if isinstance(task_input, UpstreamInput)
    ]
    assert upstream_classes == [GenerationTask, ShowerTask]
    assert [
        {
            name: (output.format, output.path.relative_to(task.task_dir).as_posix())
            for name, output in task.outputs.items()
        }
        for task in tasks
    ] == [
        {
            EVENTS_OUTPUT: (
                LHEFile,
                "process/Events/run_01/unweighted_events.lhe.gz",
            ),
            "proc_card": (ProcCard, "process/Cards/proc_card_mg5.dat"),
            "run_card": (RunCard, "process/Cards/run_card.dat"),
            "param_card": (ParamCard, "process/Cards/param_card.dat"),
        },
        {
            EVENTS_OUTPUT: (DelphesROOTFile, "particles.root"),
            "command_file": (PythiaCmnd, "pythia.cmnd"),
            "particles_card": (ParticlesCard, "particles_card.tcl"),
        },
        {
            EVENTS_OUTPUT: (DelphesROOTFile, "delphes.root"),
            SEEDED_CARD_OUTPUT: (DetectorCard, "delphes_card.tcl"),
        },
    ]


def test_a_task_records_its_fields_and_is_made_again_from_them(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job, n_events=10, n_cores=2, program_paths={"madgraph": mg5_path}
    )
    run_options = {
        "input_paths": {},
        "input_defaults": {"models_dir": "config/models"},
        "link_inputs": False,
        "timeout_seconds": None,
        "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "n_cores": 2,
    }
    assert task.run_options == run_options
    assert task.parameters == _generation_parameters(job, 10)
    record = task.run()
    assert (record.run_options, record.parameters) == (run_options, task.parameters)
    written = json.loads(task.record_path.read_text())
    assert (written["run_options"], written["parameters"]) == (
        run_options,
        {"given": task.parameters, "derived": {}},
    )
    reopened_job = production.job("HToBB", 1)
    assert reopened_job.tasks() == [task]
    assert reopened_job.get_task(task.name).program_paths == {}
    assert reopened_job.get_task(record) == task
    assert reopened_job.get_task(task.name) == task
    assert MadGraphGeneration.from_record(reopened_job, record) == task
    refusal = (
        "PythiaShower expects the record of a task with stage 'shower' and tool "
        "'pythia', got the record of the generate-madgraph task"
    )
    with pytest.raises(ValueError, match=refusal):
        PythiaShower.from_record(reopened_job, record)
    incomplete = replace(record, given_parameters={})
    refusal = (
        "The record of the generate-madgraph task of job 1 of HToBB is invalid: "
        "`parameters.given` lacks the required keys `n_events`, "
        "`process`, `run_card`, `uses_madspin`. Run omphjc generate madgraph with --force to "
        "make the task again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        MadGraphGeneration.from_record(reopened_job, incomplete)
    unknown = replace(record, run_options={**run_options, "n_threads": 4})
    unknown_setting = (
        "`run_options.n_threads` is not a run option of MadGraphGeneration"
    )
    with pytest.raises(ValueError, match=re.escape(unknown_setting)):
        MadGraphGeneration.from_record(reopened_job, unknown)
    derived = replace(record, derived_parameters={"process": {"order": "QCD=2"}})
    not_derived = (
        "`parameters.derived.process` is not a parameter that MadGraphGeneration "
        "can derive"
    )
    with pytest.raises(ValueError, match=re.escape(not_derived)):
        MadGraphGeneration.from_record(reopened_job, derived)
    tagged = PythiaShower(
        job, tag="tune-a", settings={"Tune:pp": 14}, timeout_seconds=60.0
    )
    tagged.prepare()
    assert tagged.run_options == {
        "input_paths": {},
        "input_defaults": {},
        "link_inputs": False,
        "timeout_seconds": 60.0,
        "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
    }
    assert tagged.parameters == _shower_parameters(job, {"Tune:pp": 14})


def test_a_job_makes_each_task_on_disk_as_an_object_of_its_class(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {"n_events": 10}, _write_log(job))
    _run_task(job, TaskIdentity("x", "fake", "tune-a"), {}, _write_log(job))
    _run_task(job, TASK_Y, {}, _write_log(job))
    x_task, tagged_task, y_task = production.job("HToBB", 1).tasks()
    assert [type(task) for task in (x_task, tagged_task, y_task)] == [
        FakeX,
        FakeX,
        FakeY,
    ]
    assert x_task == FakeX(job, given_parameters={"n_events": 10})
    assert tagged_task == FakeX(job, tag="tune-a")
    assert (x_task.status, x_task.record) == (TaskStatus.DONE, record)
    assert x_task.latest_log.read_text() == "finished"
    assert job.tasks("x") == [x_task, tagged_task]
    assert job.tasks("y") == [y_task]
    assert job.tasks("z") == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_task_directory_that_cannot_be_searched_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, _write_log(job))
    task_dir = job.task_dir(TASK_X)
    refusal = (
        "The tasks of job 1 of HToBB cannot all be found: "
        f"{task_dir / 'task.json'} cannot be read (Permission denied)"
    )
    task_dir.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
            job.tasks()
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(refusal)}$"):
            job.set_aside_folders()
    finally:
        task_dir.chmod(0o755)
    assert [task.name for task in job.tasks()] == ["x-fake"]


def test_a_task_json_that_is_a_link_to_nothing_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, _write_log(job))
    record_path = job.task_dir(TASK_X) / "task.json"
    record_path.unlink()
    record_path.symlink_to(record_path.parent / "missing.json")
    refusal = (
        "The tasks of job 1 of HToBB cannot all be found: "
        f"{record_path} does not exist"
    )
    with pytest.raises(MissingFileError, match=f"^{re.escape(refusal)}$"):
        job.tasks()


@pytest.mark.parametrize(
    "other_task",
    [
        pytest.param(
            "not searchable",
            marks=pytest.mark.skipif(
                not hasattr(os, "geteuid") or os.geteuid() == 0,
                reason="needs a system and a user that permissions apply to",
            ),
        ),
        "record linked to nothing",
        "invalid record",
    ],
)
def test_a_task_writes_its_record_when_another_record_of_its_job_cannot_be_read(
    production: MCProduction, other_task: str
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, _write_log(job))
    other_dir = job.job_dir / "other"
    other_dir.mkdir()
    if other_task == "record linked to nothing":
        (other_dir / "task.json").symlink_to(other_dir / "missing.json")
    elif other_task == "invalid record":
        (other_dir / "task.json").write_text("{")
    else:
        other_dir.chmod(0)
    try:
        record = _run_task(job, TASK_X, {}, _write_log(job), force=True)
    finally:
        other_dir.chmod(0o755)
    assert record.latest_run.status is RunStatus.DONE
    assert _task(job, TASK_X).record == record


def test_a_record_of_a_stage_and_tool_without_a_class_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, _write_log(job))
    unknown = TaskIdentity("x", "unknown")
    record = _record(unknown, {}, {}, (_run("failed"),))
    job.task_dir(unknown).mkdir()
    record.write(job.task_dir(unknown) / "task.json")
    refusal = 'No task class is registered for the stage "x" and the tool "unknown"'
    with pytest.raises(ValueError, match=refusal):
        job.tasks()


def test_a_record_with_settings_that_are_not_those_of_its_class_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record = _record(TASK_X, {"n_events": 10}, {}, (_run("failed"),))
    job.task_dir(TASK_X).mkdir(parents=True)
    record.write(FakeX(job).record_path)
    refusal = (
        "The record of the x-fake task of job 1 of HToBB is invalid: "
        "`run_options.n_events` is not a run option of FakeX. Run omphjc x fake with "
        "--force to make the task again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        job.tasks()


def test_a_record_with_settings_that_its_class_refuses_names_the_job(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    input_paths = {"undeclared": "x.dat"}
    record = _record(TASK_X, {"input_paths": input_paths}, {}, (_run("failed"),))
    job.task_dir(TASK_X).mkdir(parents=True)
    record.write(FakeX(job).record_path)
    with pytest.raises(ValueError) as refused:
        FakeX(job, input_paths={"undeclared": Path("x.dat")})
    refusal = (
        "The record of the x-fake task of job 1 of HToBB is invalid: "
        f"{refused.value} Run omphjc x fake with --force to make the task again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        job.tasks()


def test_a_recorded_setting_of_another_type_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record = _record(TASK_X, {"timeout_seconds": "600"}, {}, (_run("failed"),))
    job.task_dir(TASK_X).mkdir(parents=True)
    record.write(FakeX(job).record_path)
    refusal = (
        "The record of the x-fake task of job 1 of HToBB is invalid: "
        "`run_options.timeout_seconds` must be a number, got '600'. Run omphjc x fake "
        "with --force to make the task again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        job.tasks()
    record = replace(
        record, run_options={"input_defaults": {}, "heartbeat_seconds": "fast"}
    )
    record.write(FakeX(job).record_path)
    refusal = (
        "The record of the x-fake task of job 1 of HToBB is invalid: "
        "`run_options.heartbeat_seconds` must be a number, got 'fast'. Run omphjc x "
        "fake with --force to make the task again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        job.tasks()


class NullableSettingTask(FakeTask):
    """A task with a run option that may be ``None`` and has another default."""

    stage: ClassVar[Stage] = X_STAGE
    limit: int | None = run_option(default=9)


def test_a_recorded_null_is_read_back_as_none(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    record = _record(TASK_X, {"limit": None}, {}, (_run("failed"),))
    assert NullableSettingTask.from_record(job, record).limit is None
    omitted = replace(record, run_options={"input_defaults": {}})
    assert NullableSettingTask.from_record(job, omitted).limit == 9


def test_a_task_setting_can_merge_by_key_or_take_a_complete_mapping(
    production: MCProduction,
) -> None:
    class Worker(FakeX):
        limits: dict[str, int] = run_option(
            default_factory=lambda: {"time": 10, "memory": 512}, merge=True
        )

    job = production.job("HToBB", 1)
    assert Worker(job, limits={"time": 1}).limits == {"time": 1, "memory": 512}
    assert Worker(job, limits=Replace({"time": 1})).limits == {"time": 1}
    record = _record(TASK_X, {"limits": {"time": 1}}, {}, (_run("failed"),))
    assert Worker.from_record(job, record).limits == {"time": 1}


_PACKAGE_TASKS_SOURCE = textwrap.dedent("""
    from __future__ import annotations

    from dataclasses import dataclass
    from pathlib import Path
    from typing import Any, ClassVar

    from omphjc.jobs import Task, run_option
    from omphjc.stages import Stage

    TaskInput = tuple[str, ...]


    class LabelledNote(Task):
        stage: ClassVar[Stage] = Stage("label")
        tool: ClassVar[str] = "note"

        class_name: str

        def execute(self, programs: Any) -> None:
            pass


    class NoteList(Task):
        stage: ClassVar[Stage] = Stage("label")
        tool: ClassVar[str] = "list"

        labels: TaskInput = run_option(default=())

        def execute(self, programs: Any) -> None:
            pass


    class SourceCopy(Task):
        stage: ClassVar[Stage] = Stage("copy")
        tool: ClassVar[str] = "copier"

        source: Path = run_option()

        def execute(self, programs: Any) -> None:
            pass


    @dataclass(frozen=True, kw_only=True)
    class SourceSetting:
        source: Path | None = run_option(default=None)


    class InheritedSourceCopy(SourceSetting, Task):
        stage: ClassVar[Stage] = Stage("copy")
        tool: ClassVar[str] = "inherited"

        def execute(self, programs: Any) -> None:
            pass
    """)


@pytest.fixture
def package_tasks(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Return a module of task classes of another package, with postponed annotations."""
    module = types.ModuleType("package_tasks")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(_PACKAGE_TASKS_SOURCE, module.__dict__)
    return module


def test_a_task_class_may_name_a_setting_class_name(
    production: MCProduction, package_tasks: types.ModuleType
) -> None:
    job = production.job("HToBB", 1)
    task = package_tasks.LabelledNote(job, class_name="QCD")
    record = task.run()
    reopened_job = production.job("HToBB", 1)
    assert package_tasks.LabelledNote.from_record(reopened_job, record) == task


def test_a_setting_is_read_back_by_the_annotation_in_the_module_of_its_class(
    production: MCProduction, package_tasks: types.ModuleType
) -> None:
    job = production.job("HToBB", 1)
    task = package_tasks.NoteList(job, labels=("a", "b"))
    record = task.run()
    reopened = package_tasks.NoteList.from_record(production.job("HToBB", 1), record)
    assert reopened == task
    assert reopened.labels == ("a", "b")


@pytest.mark.parametrize("class_name", ["SourceCopy", "InheritedSourceCopy"])
def test_a_task_of_a_package_class_with_a_setting_that_holds_a_path_is_refused(
    production: MCProduction,
    package_tasks: types.ModuleType,
    tmp_path: Path,
    class_name: str,
) -> None:
    task_class = getattr(package_tasks, class_name)
    message = f'^The run option "source" of {class_name} holds a path'
    with pytest.raises(TypeError, match=message):
        task_class(production.job("HToBB", 1), source=tmp_path / "source.txt")


def test_a_registry_lists_its_classes_in_the_order_they_were_registered() -> None:
    registry = TaskRegistry()
    assert registry.classes() == []
    registry.register(FakeY)
    registry.register(FakeX)
    registry.register(FakeY)
    assert registry.classes() == [FakeY, FakeX]


def test_a_registry_holds_one_class_per_stage_and_tool() -> None:
    registry = TaskRegistry()
    assert registry.register(FakeX) is FakeX
    assert registry.register(FakeX) is FakeX
    assert registry.get(TaskIdentity("x", "fake", "tune-a")) is FakeX

    class SecondFakeX(FakeTask):
        stage: ClassVar[Stage] = X_STAGE

    refusal = (
        "The tasks of stage 'x' and tool 'fake' already have the class FakeX, so "
        "SecondFakeX cannot be registered for them"
    )
    with pytest.raises(ValueError, match=refusal):
        registry.register(SecondFakeX)
    with pytest.raises(ValueError, match="No task class is registered"):
        registry.get(TASK_Y)


STUDY_TASKS_SOURCE = """\
from omphjc.jobs import TASK_REGISTRY
from omphjc.tasks import PythiaShower


@TASK_REGISTRY.register
class StudyShower(PythiaShower):
    tool = "study"
"""


def _study_entry_points(module_name: str) -> Callable[..., list[EntryPoint]]:
    """Return a stand-in for `entry_points` with one entry point naming `module_name`."""
    entry_point = EntryPoint(
        name="study", value=module_name, group=TaskRegistry.entry_point_group
    )

    def study_entry_points(*, group: str) -> list[EntryPoint]:
        return [entry_point] if group == entry_point.group else []

    return study_entry_points


def test_a_registry_imports_the_modules_that_entry_points_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "study_tasks.py").write_text(STUDY_TASKS_SOURCE)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(
        "omphjc.jobs.task_registry.entry_points", _study_entry_points("study_tasks")
    )
    task_class = TASK_REGISTRY.get(TaskIdentity("shower", "study"))
    assert task_class.__name__ == "StudyShower"
    assert task_class.__module__ == "study_tasks"


def test_a_registry_imports_the_entry_points_before_it_lists_its_classes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = STUDY_TASKS_SOURCE.replace('tool = "study"', 'tool = "listed-study"')
    (tmp_path / "listed_study_tasks.py").write_text(source)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(
        "omphjc.jobs.task_registry.entry_points",
        _study_entry_points("listed_study_tasks"),
    )
    listed = [
        task_class
        for task_class in TASK_REGISTRY.classes()
        if task_class.tool == "listed-study"
    ]
    assert [task_class.__module__ for task_class in listed] == ["listed_study_tasks"]
    with monkeypatch.context() as broken:
        broken.setattr(
            "omphjc.jobs.task_registry.entry_points",
            _study_entry_points("absent_study_tasks"),
        )
        with pytest.raises(ImportError, match='^Cannot load "absent_'):
            TaskRegistry().classes()


def test_a_registry_names_the_entry_point_whose_module_cannot_be_imported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omphjc.jobs.task_registry.entry_points",
        _study_entry_points("absent_study_tasks"),
    )
    refusal = (
        'Cannot load "absent_study_tasks", which the entry point "study" of the '
        "group \"omphjc.tasks\" names: No module named 'absent_study_tasks'. "
        "Repair or uninstall the package that declares the entry point."
    )
    with pytest.raises(ImportError, match=f"^{re.escape(refusal)}$"):
        TaskRegistry().get(TaskIdentity("shower", "study"))


def test_a_registry_names_the_entry_point_that_names_no_object_of_its_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omphjc.jobs.task_registry.entry_points",
        _study_entry_points("omphjc.tasks:NoSuchTask"),
    )
    with pytest.raises(ImportError, match='^Cannot load "omphjc.tasks:NoSuchTask"'):
        TaskRegistry().get(TaskIdentity("shower", "study"))


def test_omphjc_names_the_module_of_its_task_classes_as_an_entry_point() -> None:
    script = (
        "import sys\n"
        "from omphjc.jobs import TASK_REGISTRY, TaskIdentity\n"
        "assert 'omphjc.tasks' not in sys.modules\n"
        "print(TASK_REGISTRY.get(TaskIdentity('generate', 'madgraph')).__name__)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout == "MadGraphGeneration\n"


def test_a_task_without_a_record_has_no_latest_log(production: MCProduction) -> None:
    task = _task(production.job("HToBB", 1), TASK_X)
    assert task.record is None
    with pytest.raises(ValueError, match="has no run"):
        _ = task.latest_log


@pytest.mark.parametrize(
    ("parameters", "force"), [({"n_events": 20}, False), ({}, True)]
)
def test_a_new_record_removes_the_logs_of_the_runs_it_drops(
    production: MCProduction, parameters: dict[str, Any], force: bool
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(TerminationError):
        _run_task(job, TASK_X, {}, _write_log_then_stop)
    logs_dir = job.task_dir(TASK_X) / "logs"
    (logs_dir / "notes.txt").write_text("mine")
    record = _run_task(job, TASK_X, parameters, _write_log(job), force=force)
    assert len(record.runs) == 1
    assert sorted(path.name for path in logs_dir.iterdir()) == [
        f"{record.latest_run.run_id}.log",
        "notes.txt",
    ]


def test_a_dropped_run_whose_id_is_not_a_plain_name_is_refused(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    outside_path = tmp_path / "outside.log"
    outside_path.write_text("not a log of the task")
    record = _record(
        TASK_X,
        {},
        {},
        (
            TaskRun(
                run_id="../../../../outside",
                status=RunStatus.FAILED,
                started=_STARTED,
                host="h",
                heartbeat_seconds=HEARTBEAT_INTERVAL_SECONDS,
                omphjc_version="0.1.0",
            ),
        ),
    )
    job.task_dir(TASK_X).mkdir(parents=True)
    record.write(_task(job, TASK_X).record_path)
    with pytest.raises(ValueError, match="Invalid path component"):
        _run_task(job, TASK_X, {"n_events": 20}, _write_log(job))
    assert outside_path.read_text() == "not a log of the task"
    assert _task(job, TASK_X).record == record


def test_a_run_whose_log_directory_cannot_be_made_is_recorded_as_failed(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_directory = Path.mkdir

    def refuse_log_directories(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.name == "logs":
            raise PermissionError("no log directory")
        make_directory(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse_log_directories)
    job = production.job("HToBB", 1)
    with pytest.raises(PermissionError):
        _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    record = _task(job, TASK_X).record
    assert record is not None
    assert record.latest_run.status == "failed"
    assert record.latest_run.message == "no log directory"


@pytest.mark.parametrize(
    ("error", "recorded_error"),
    [
        (TerminationError("terminated by signal 15"), "terminated by signal 15"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
    ],
    ids=["sigterm", "keyboard"],
)
def test_a_run_that_a_signal_ended_is_recorded_as_interrupted(
    production: MCProduction, error: BaseException, recorded_error: str
) -> None:
    def stop(programs: ProgramSession) -> RunResult:
        raise error

    job = production.job("HToBB", 1)
    with pytest.raises(type(error)):
        _run_task(job, TASK_X, {}, stop)
    record = _task(job, TASK_X).record
    assert record is not None
    interrupted_run = record.latest_run
    assert interrupted_run.status == "interrupted"
    assert interrupted_run.message == recorded_error
    assert interrupted_run.finished is not None
    rerun = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert [run.status for run in rerun.runs] == ["interrupted", "done"]


def test_an_interrupted_run_records_the_processor_time_of_its_program(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    busy_path = _task(job, TASK_X).task_dir / "busy"
    code = (
        "import time; from pathlib import Path; s = time.process_time()\n"
        "while time.process_time() - s < 0.2: pass\n"
        "Path('busy').write_text('done'); time.sleep(60)"
    )
    wait = subprocess.Popen.wait
    calls = 0

    def wait_interrupted_once_busy(
        process: subprocess.Popen[bytes], timeout: float | None = None
    ) -> int:
        nonlocal calls
        calls += 1
        if calls > 1:
            return wait(process, timeout)
        deadline = time.monotonic() + 10
        while not busy_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert busy_path.exists()
        raise KeyboardInterrupt

    def run_busy_program(programs: ProgramSession) -> RunResult:
        programs.run([sys.executable, "-c", code], failure_message="python failed")
        raise AssertionError("the program must be interrupted")

    monkeypatch.setattr(subprocess.Popen, "wait", wait_interrupted_once_busy)
    with pytest.raises(KeyboardInterrupt):
        _run_task(job, TASK_X, {}, run_busy_program)
    record = _task(job, TASK_X).record
    assert record is not None
    assert record.latest_run.status == "interrupted"
    assert record.latest_run.usage["cpu_seconds"] >= 0.15


def test_a_failure_without_a_message_is_recorded_by_its_type(
    production: MCProduction,
) -> None:
    def fail_without_message(programs: ProgramSession) -> RunResult:
        raise AssertionError

    job = production.job("HToBB", 1)
    with pytest.raises(AssertionError):
        _run_task(job, TASK_X, {}, fail_without_message)
    record = _task(job, TASK_X).record
    assert record is not None
    assert record.latest_run.status == "failed"
    assert record.latest_run.message == "AssertionError"


@pytest.mark.parametrize("fails", [False, True], ids=["finishes", "fails"])
def test_a_run_replaced_by_a_newer_run_leaves_that_runs_record(
    production: MCProduction, fails: bool
) -> None:
    job = production.job("HToBB", 1)
    replaced_run_ids: list[str] = []
    newer_records: list[TaskRecord] = []

    def body(programs: ProgramSession) -> RunResult:
        replaced_run_ids.append(programs.log_path.stem)
        newer_record = TaskRecord.running(
            job.identity,
            TASK_X,
            {},
            {"n_events": 20},
            {},
            heartbeat_seconds=HEARTBEAT_INTERVAL_SECONDS,
        )
        newer_record.write(_task(job, TASK_X).record_path)
        newer_records.append(newer_record)
        if fails:
            raise RuntimeError("boom")
        return _make_output(job)

    with pytest.raises(ReplacedRunError) as refusal:
        _run_task(job, TASK_X, {"n_events": 10}, body)
    (replaced_run_id,) = replaced_run_ids
    (newer_record,) = newer_records
    assert _task(job, TASK_X).record == newer_record
    status = "failed" if fails else "done"
    assert str(refusal.value) == (
        f"Run {replaced_run_id!r} of the x-fake task in {job.job_dir} is not recorded "
        f"as {status}: run {newer_record.latest_run.run_id!r} of the task started "
        "before it ended"
    )
    assert isinstance(refusal.value.__context__, RuntimeError) is fails


def test_a_task_is_refused_while_another_process_holds_its_lock(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, body=lambda programs: _make_output(job))
    task.task_dir.mkdir(parents=True)
    other_process = FileLock(task.task_dir / LOCK_FILE)
    assert other_process.acquire()
    message = (
        f'The task "x-fake" of {job.job_dir} is in use by another process. '
        "Wait for it to end, or stop it."
    )
    for options in ({}, {"force": True}):
        with pytest.raises(TaskLockedError, match=re.escape(message)):
            task.run(**options)
    assert not task.record_path.exists()
    assert task.run(locked=False).is_done
    other_process.release()


def test_a_second_run_of_a_running_task_is_refused_with_the_run_that_holds_it(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    refusals: list[str] = []

    def run_again(programs: ProgramSession) -> RunResult:
        second = _task(job, TASK_X, body=lambda programs: _make_output(job))
        with pytest.raises(TaskLockedError) as refusal:
            second.run(force=True)
        refusals.append(str(refusal.value))
        return _make_output(job)

    record = _run_task(job, TASK_X, {}, run_again)
    run = record.latest_run
    started = datetime.fromisoformat(run.started)
    assert refusals == [
        f'The task "x-fake" of {job.job_dir} is in use by another process (latest '
        f"recorded run: {run.run_id} on {run.host}, started "
        f"{started:%Y-%m-%d %H:%M} UTC). Wait for it to end, or stop it."
    ]
    assert record.is_done and len(record.runs) == 1


def test_the_lock_file_of_a_task_stays_once_the_task_has_a_record(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)

    def fail(programs: ProgramSession) -> RunResult:
        raise RuntimeError("failed")

    with pytest.raises(RuntimeError, match="failed"):
        _run_task(job, TASK_X, {}, fail)
    lock_path = job.task_dir(TASK_X) / LOCK_FILE
    assert lock_path.is_file()
    assert _run_task(job, TASK_X, {}, lambda programs: _make_output(job)).is_done
    assert lock_path.is_file()


def test_a_refused_request_removes_the_lock_and_the_directories_made_for_it(
    production: MCProduction,
    monkeypatch: pytest.MonkeyPatch,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    def refuse(task: Task) -> None:
        raise ValueError("refused")

    monkeypatch.setattr(FakeX, "validate", refuse)
    job = production.job("HToBB", 1)
    assert not job.job_dir.parent.exists()
    with pytest.raises(ValueError, match="refused"):
        _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert_task_left_out(job, "x-fake", job.job_dir.parent)

    _run_task(job, TASK_Y, {}, lambda programs: _make_output(job, TASK_Y))
    with pytest.raises(ValueError, match="refused"):
        _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert_task_left_out(job, "x-fake", job.task_dir(TASK_X))


def test_a_task_whose_lock_cannot_be_taken_is_refused_with_the_reason(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(fd: int) -> bool:
        raise LockingUnsupportedError(errno.ENOLCK, os.strerror(errno.ENOLCK))

    monkeypatch.setattr(file_lock_module, "_lock", refused)
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, body=lambda programs: _make_output(job))
    with pytest.raises(LockingUnsupportedError) as refusal:
        task.run()
    assert str(refusal.value) == (
        f'The task "x-fake" of {job.job_dir} cannot be locked: '
        f"{os.strerror(errno.ENOLCK)} ({task.task_dir / LOCK_FILE}). Run the "
        "command again with --no-lock to go on without the lock, if no other "
        "process can run the task at the same time."
    )
    assert os.listdir(task.task_dir) == [LOCK_FILE]
    assert task.run(locked=False).is_done


def test_a_lock_file_that_cannot_be_opened_is_refused_without_a_remedy(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, body=lambda programs: _make_output(job))
    (task.task_dir / LOCK_FILE).mkdir(parents=True)
    with pytest.raises(OSError) as refusal:
        task.run()
    assert not isinstance(refusal.value, LockingUnsupportedError)
    assert "--no-lock" not in str(refusal.value)
    assert os.listdir(task.task_dir) == [LOCK_FILE]


def test_a_refused_request_keeps_a_lock_file_that_it_did_not_create(
    production: MCProduction,
) -> None:
    class Refusing(FakeX):
        def validate_run(self) -> None:
            raise ValueError("The request is refused")

    job = production.job("HToBB", 1)
    task = Refusing(job)
    task.task_dir.mkdir(parents=True)
    (task.task_dir / LOCK_FILE).write_text("kept")
    with pytest.raises(ValueError, match="The request is refused"):
        task.run()
    assert (task.task_dir / LOCK_FILE).read_text() == "kept"


@pytest.mark.parametrize("locked", [True, False], ids=["locked", "no-lock"])
def test_a_task_directory_that_is_a_link_is_refused_before_anything_is_written(
    production: MCProduction, tmp_path: Path, locked: bool
) -> None:
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, body=lambda programs: _make_output(job))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    task.task_dir.parent.mkdir(parents=True)
    task.task_dir.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(UnreadableFileError, match="is a symbolic link"):
        task.run(locked=locked)
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("dry_run", [False, True], ids=["clean", "dry-run"])
def test_a_clean_refuses_a_task_directory_that_is_a_link(
    production: MCProduction, tmp_path: Path, dry_run: bool
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    task_dir = job.task_dir(TASK_X)
    elsewhere = task_dir.rename(tmp_path / "elsewhere")
    task_dir.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(UnreadableFileError, match="is a symbolic link"):
        job.clear_set_aside_folders(dry_run=dry_run)
    assert LOCK_FILE in os.listdir(elsewhere)


def test_a_lock_interrupted_once_it_is_taken_is_released(
    production: MCProduction,
    monkeypatch: pytest.MonkeyPatch,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    job = production.job("HToBB", 1)
    acquire = FileLock.acquire

    def take_then_interrupt(file_lock: FileLock) -> bool:
        assert acquire(file_lock)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(FileLock, "acquire", take_then_interrupt)
        with pytest.raises(KeyboardInterrupt), TaskLock(job, "x-fake"):
            pytest.fail("the block runs after the interruption")
    assert_task_left_out(job, "x-fake", job.job_dir)


def test_a_task_lock_that_is_entered_already_is_refused_and_stays_held(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    lock = TaskLock(job, "x-fake")
    entered = f'The TaskLock of the task "x-fake" of {job.job_dir} is already entered'
    with lock:
        with pytest.raises(RuntimeError, match=f"^{re.escape(entered)}$"), lock:
            pytest.fail("the lock is entered twice")
        assert not FileLock(lock.task_dir / LOCK_FILE).acquire()
    with lock:
        assert not FileLock(lock.task_dir / LOCK_FILE).acquire()


@pytest.mark.parametrize(
    ("artifact", "task_name"),
    [
        (LOCK_FILE, LOCK_FILE),
        (f"./{LOCK_FILE}", LOCK_FILE),
        ("OMPHJC-LOCK", LOCK_FILE),
        ("TASK.JSON", "task.json"),
        (f"{LOGS_DIR}/extra.log", LOGS_DIR),
        ("Logs/extra.log", LOGS_DIR),
    ],
)
def test_a_task_that_writes_at_a_name_that_every_task_uses_is_refused(
    production: MCProduction, artifact: str, task_name: str
) -> None:
    class Colliding(FakeX):
        @property
        def artifacts(self) -> tuple[str, ...]:
            return (artifact,)

    job = production.job("HToBB", 1)
    task = Colliding(job, body=lambda programs: _make_output(job))
    with pytest.raises(
        ValueError,
        match=re.escape(
            f'Colliding writes "{artifact}" in the directory of its task, where '
            f'every task uses the name "{task_name}"'
        ),
    ):
        task.run(locked=False)
    assert not job.job_dir.exists()


def test_a_lock_refusal_leaves_out_a_run_whose_start_cannot_be_read(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task = _task(job, TASK_X, body=lambda programs: _make_output(job))
    task.task_dir.mkdir(parents=True)
    _record(TASK_X, {}, {}, (_run("running"),)).write(task.record_path)
    record = json.loads(task.record_path.read_text())
    record["runs"][0]["started"] = None
    task.record_path.write_text(json.dumps(record))
    other_process = FileLock(task.task_dir / LOCK_FILE)
    assert other_process.acquire()
    with pytest.raises(TaskLockedError) as refusal:
        task.run(force=True)
    other_process.release()
    assert str(refusal.value) == (
        f'The task "x-fake" of {job.job_dir} is in use by another process. Wait '
        "for it to end, or stop it."
    )


@pytest.mark.parametrize(
    "started",
    [None, "t", "2026-10-23T01:00:00", "0001-01-01T00:00:00+01:00"],
    ids=["none", "text", "no-offset", "before-year-1-in-utc"],
)
def test_a_run_whose_start_is_not_a_time_with_its_offset_is_invalid(
    tmp_path: Path, started: object
) -> None:
    record_path = tmp_path / TaskRecord.file_name
    _record(TASK_X, {}, {}, (_run("failed"),)).write(record_path)
    record = json.loads(record_path.read_text())
    record["runs"][0]["started"] = started
    record_path.write_text(json.dumps(record))
    with pytest.raises(InvalidFileError, match="the start of a run must be a time"):
        TaskRecord.read(record_path)


def test_the_start_of_a_run_is_given_in_utc() -> None:
    run = replace(_run("done"), started="2026-10-23T03:00:00+02:00")
    assert run.start_time == datetime(2026, 10, 23, 1, tzinfo=timezone.utc)


def test_a_run_whose_record_was_deleted_records_its_end(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)

    def delete_record_then_finish(programs: ProgramSession) -> RunResult:
        _task(job, TASK_X).record_path.unlink()
        return _make_output(job)

    record = _run_task(job, TASK_X, {}, delete_record_then_finish)
    assert record.is_done
    assert _task(job, TASK_X).record == record


PARAMETERS = {"n_events": 10}
INPUT_FINGERPRINTS = {"events": "lhe-v1:original", "pileup": "lhe-v1:minimum-bias"}
CHANGED_INPUT_FINGERPRINTS = {**INPUT_FINGERPRINTS, "events": "lhe-v1:changed"}
CHANGED_INPUT = (
    "  fingerprint of events: expected lhe-v1:original, got lhe-v1:changed\n"
)


def _run_on_inputs(
    job: Job,
    input_fingerprints: dict[str, str],
    *,
    parameters: Mapping[str, Any] = PARAMETERS,
    body: TaskBody | None = None,
    **options: bool,
) -> TaskRecord:
    """Run the reader task of `job` on inputs with `input_fingerprints`.

    The task has `parameters`. `body` makes its files, and by default it makes
    one output in the directory of the task.
    """
    task = _task(
        job,
        TASK_READER,
        given_parameters=dict(parameters),
        given_input_fingerprints=input_fingerprints,
        body=body or (lambda programs: _make_output(job, TASK_READER)),
    )
    return task.run(**options)


def _acceptances(record: TaskRecord) -> dict[str, str | None]:
    """Return the fingerprint each input of `record` was accepted for, or ``None``."""
    return {
        input_name: (
            None
            if input_name not in record.accepted
            else record.accepted[input_name].fingerprint
        )
        for input_name in record.inputs
    }


def _read_input(
    job: Job, task_name: str, input_name: str, fingerprint: str
) -> TaskFile:
    """Return the input `input_name` that the reader task read from `task_name`.

    It is the input as the record of the reader task holds it.
    """
    return TaskFile(
        task=task_name,
        path=job.job_dir / task_name / input_name,
        fingerprint=fingerprint,
        n_bytes=0,
        output=EVENTS_OUTPUT,
    )


def test_a_task_records_each_input_apart_from_its_parameters(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record = _run_on_inputs(job, INPUT_FINGERPRINTS)
    assert record.parameters == PARAMETERS
    assert record.inputs == {
        "events": _read_input(job, "y-events", "events", "lhe-v1:original"),
        "pileup": _read_input(job, "y-pileup", "pileup", "lhe-v1:minimum-bias"),
    }
    assert record.accepted == {}
    assert record.input_fingerprints == INPUT_FINGERPRINTS
    assert _run_on_inputs(job, INPUT_FINGERPRINTS) == record
    other_pileup = {**INPUT_FINGERPRINTS, "pileup": "lhe-v1:other"}
    with pytest.raises(ValueError) as refusal:
        _run_on_inputs(job, other_pileup)
    assert str(refusal.value).splitlines()[1:-1] == [
        "  fingerprint of pileup: expected lhe-v1:minimum-bias, got lhe-v1:other"
    ]


def test_a_done_task_whose_inputs_changed_is_refused_with_the_ways_out(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    done_record = _run_on_inputs(job, INPUT_FINGERPRINTS)
    with pytest.raises(ValueError) as refusal:
        _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS)
    assert str(refusal.value) == (
        "The current inputs are inconsistent with those of the existing "
        f"x-reader task in {job.job_dir} (x-reader/task.json):\n" + CHANGED_INPUT + ""
        "Run this command again with --accept-input to keep its result for the "
        "current inputs, or with --force to replace it."
    )
    assert _task(job, TASK_READER).record == done_record
    forced = _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, force=True)
    assert forced.input_fingerprints == CHANGED_INPUT_FINGERPRINTS
    assert len(forced.runs) == 1


def test_a_done_task_that_reads_other_inputs_is_told_to_use_force(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    done_record = _run_on_inputs(job, INPUT_FINGERPRINTS)
    events_only = {EVENTS_INPUT: INPUT_FINGERPRINTS[EVENTS_INPUT]}
    for accept_input in (False, True):
        with pytest.raises(ValueError) as refusal:
            _run_on_inputs(job, events_only, accept_input=accept_input)
        assert str(refusal.value).splitlines()[-1] == (
            "Run this command again with --force to replace its result."
        )
    assert _task(job, TASK_READER).record == done_record


def test_an_accepted_input_keeps_a_done_task_without_a_run(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    done_record = _run_on_inputs(job, INPUT_FINGERPRINTS)
    accepted_record = _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=True)
    assert _acceptances(accepted_record) == {"events": "lhe-v1:changed", "pileup": None}
    assert accepted_record.is_done
    assert (
        accepted_record.parameters,
        accepted_record.input_fingerprints,
        accepted_record.runs,
        accepted_record.result,
    ) == (
        done_record.parameters,
        done_record.input_fingerprints,
        done_record.runs,
        done_record.result,
    )
    assert _task(job, TASK_READER).record == accepted_record
    written_paths: list[Path] = []

    def write(record: RecordFile, path: Path) -> None:
        written_paths.append(path)

    monkeypatch.setattr(RecordFile, "write", write)
    for input_fingerprints in (CHANGED_INPUT_FINGERPRINTS, INPUT_FINGERPRINTS):
        for accept_input in (False, True):
            kept_record = _run_on_inputs(
                job, input_fingerprints, accept_input=accept_input
            )
            assert kept_record == accepted_record
    assert written_paths == []


def test_each_input_is_accepted_on_its_own(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    _run_on_inputs(job, INPUT_FINGERPRINTS)
    other_pileup = {**INPUT_FINGERPRINTS, "pileup": "lhe-v1:other"}
    pileup_record = _run_on_inputs(job, other_pileup, accept_input=True)
    assert _acceptances(pileup_record) == {"events": None, "pileup": "lhe-v1:other"}
    both_changed = {**other_pileup, "events": "lhe-v1:changed"}
    both_record = _run_on_inputs(job, both_changed, accept_input=True)
    assert _acceptances(both_record) == {
        "events": "lhe-v1:changed",
        "pileup": "lhe-v1:other",
    }
    assert both_record.inputs["pileup"] == pileup_record.inputs["pileup"]
    assert _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS) == both_record
    assert _run_on_inputs(job, other_pileup) == both_record


def test_a_later_acceptance_replaces_the_earlier_one(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    _run_on_inputs(job, INPUT_FINGERPRINTS)
    _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=True)
    later_input_fingerprints = {**INPUT_FINGERPRINTS, "events": "lhe-v1:later"}
    later_record = _run_on_inputs(job, later_input_fingerprints, accept_input=True)
    assert _acceptances(later_record) == {"events": "lhe-v1:later", "pileup": None}
    assert _run_on_inputs(job, later_input_fingerprints) == later_record
    with pytest.raises(ValueError, match=CHANGED_INPUT):
        _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS)


def test_other_parameters_are_refused_before_the_inputs_are_compared(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    done_record = _run_on_inputs(job, INPUT_FINGERPRINTS)
    for accept_input in (False, True):
        with pytest.raises(ValueError, match="n_events: expected 10") as refusal:
            _run_on_inputs(
                job,
                CHANGED_INPUT_FINGERPRINTS,
                parameters={"n_events": 20},
                accept_input=accept_input,
            )
        assert "fingerprint of events" not in str(refusal.value)
    with pytest.raises(ValueError, match="cannot both be set"):
        _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=True, force=True)
    assert _task(job, TASK_READER).record == done_record


def test_accept_input_changes_nothing_for_a_task_that_is_not_done(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(RuntimeError, match="boom"):
        _run_on_inputs(job, INPUT_FINGERPRINTS, body=_fail, accept_input=True)
    failed_record = _task(job, TASK_READER).record
    assert failed_record is not None
    assert failed_record.latest_run.status == "failed"
    record = _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=True)
    assert record.is_done and len(record.runs) == 1
    assert record.input_fingerprints == CHANGED_INPUT_FINGERPRINTS
    assert _acceptances(record) == {"events": None, "pileup": None}


def test_a_record_holds_an_accepted_input_only_when_its_latest_run_is_done() -> None:
    accepted = AcceptedInput("lhe-v1:changed", "t")
    acceptance = "so no input should hold an acceptance, but 'events' holds one"
    with pytest.raises(ValueError, match=acceptance):
        _record(TASK_READER, {}, {}, (_run("failed"),), accepted={"events": accepted})
    both = "but 'events' and 'pileup' hold one"
    with pytest.raises(ValueError, match=both):
        _record(
            TASK_READER,
            {},
            {},
            (_run("failed"),),
            accepted={"events": accepted, "pileup": accepted},
        )


def test_a_task_that_lost_an_output_runs_again_only_on_the_inputs_it_ran_on(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_on_inputs(job, INPUT_FINGERPRINTS)
    _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=True)
    (job.task_dir(TASK_READER) / "out.txt").unlink()
    refusal = (
        CHANGED_INPUT + "Run this command again with --force to replace its result."
    )
    for accept_input in (False, True):
        with pytest.raises(ValueError, match=re.escape(refusal)):
            _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, accept_input=accept_input)
    rerun = _run_on_inputs(job, INPUT_FINGERPRINTS)
    assert len(rerun.runs) == 2
    assert _acceptances(rerun) == {"events": None, "pileup": None}
    with pytest.raises(ValueError, match=CHANGED_INPUT):
        _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS)
    forced = _run_on_inputs(job, CHANGED_INPUT_FINGERPRINTS, force=True)
    assert forced.input_fingerprints == CHANGED_INPUT_FINGERPRINTS
    assert _acceptances(forced) == {"events": None, "pileup": None}


def test_two_jobs_opened_on_one_directory_keep_the_records_of_both_tasks(
    production: MCProduction,
) -> None:
    first = production.job("HToBB", 1)
    second = production.job("HToBB", 1)
    x_record = _run_task(first, TASK_X, {}, lambda programs: _make_output(first))
    y_record = _run_task(second, TASK_Y, {}, lambda programs: RunResult())
    job = production.job("HToBB", 1)
    assert [task.name for task in job.tasks()] == ["x-fake", "y-fake"]
    assert [task.name for task in job.tasks("y")] == ["y-fake"]
    assert _task(job, TASK_X).record == x_record
    assert _task(job, TASK_Y).record == y_record


def test_a_record_of_another_identity_with_the_same_name_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    tagged = TaskIdentity("x", "fake", "tune-a")
    record = _run_task(job, tagged, {}, lambda programs: _make_output(job, tagged))
    assert _task(job, tagged).name == "x-fake-tune-a"
    same_name = TaskIdentity("x", "fake-tune-a")
    assert same_name.name == tagged.name
    another_task = (
        "task.json is the record of another task named x-fake-tune-a: expected "
        "stage 'x', tool 'fake-tune-a' and no tag, got stage 'x', tool 'fake' and "
        "tag 'tune-a'. Give one of the two tasks another tag."
    )
    with pytest.raises(ValueError, match=re.escape(another_task)):
        _ = _task(job, same_name).record
    with pytest.raises(ValueError, match="is the record of"):
        _run_task(job, same_name, {}, lambda programs: _make_output(job))
    assert _task(job, tagged).record == record


def test_a_record_in_a_directory_of_another_name_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    job.task_dir(TASK_X).rename(job.job_dir / "renamed")
    renamed = "its directory is named renamed.\nName the directory x-fake again"
    with pytest.raises(FileReadError, match=renamed):
        job.tasks()
    # The record itself refuses its place, however it is read.
    record_path = job.job_dir / "renamed" / TaskRecord.file_name
    for required in (True, False):
        with pytest.raises(InvalidFileError, match=renamed) as refusal:
            TaskRecord.read(record_path, required=required)
        assert refusal.value.path == record_path
    assert TaskRecord.read(job.task_dir(TASK_X) / "task.json", required=False) is None


def test_a_record_without_an_identity_is_refused(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    record_path = _task(job, TASK_X).record_path
    written = json.loads(record_path.read_text())
    del written["identity"]
    record_path.write_text(json.dumps(written))
    with pytest.raises(ValueError, match="invalid content"):
        _ = _task(job, TASK_X).record


def test_a_task_is_found_by_the_record_in_its_own_directory(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    record_path = _task(job, TASK_X).record_path
    deeper_dir = job.task_dir(TASK_X) / "deeper"
    deeper_dir.mkdir()
    shutil.copy(record_path, deeper_dir / "task.json")
    shutil.copy(record_path, job.job_dir / "task.json")
    (job.job_dir / "empty").mkdir()
    assert [task.name for task in job.tasks()] == ["x-fake"]


def test_a_job_has_a_task_whose_directory_holds_anything_at_its_record(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record_path = job.task_dir(TASK_X) / TaskRecord.file_name
    assert not job.has_task(TASK_X.name)
    record_path.mkdir(parents=True)
    assert job.has_task(TASK_X.name)
    record_path.rmdir()
    record_path.write_text("{")
    assert job.has_task(TASK_X.name)
    assert not job.has_task(TASK_Y.name)
    with pytest.raises(ValueError, match="Invalid path component"):
        job.has_task(f"../{TASK_X.name}")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a system and a user that permissions apply to",
)
def test_a_job_refuses_to_tell_whether_it_has_a_task_it_cannot_search(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    task_dir = job.task_dir(TASK_X)
    task_dir.mkdir(parents=True)
    message = f"{task_dir / 'task.json'} cannot be read (Permission denied)"
    task_dir.chmod(0)
    try:
        with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
            job.has_task(TASK_X.name)
    finally:
        task_dir.chmod(0o755)
    assert not job.has_task(TASK_X.name)


def test_a_job_gives_no_record_of_a_task_with_nothing_at_its_record(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    assert job.get_task_record(TASK_X.name, required=False) is None
    record_path = job.task_dir(TASK_X) / TaskRecord.file_name
    record_path.parent.mkdir(parents=True)
    record_path.symlink_to(tmp_path / "missing.json")
    assert job.get_task_record(TASK_X.name, required=False) is None
    gone = f"{job.job_dir} has no task named {TASK_X.name}"
    with pytest.raises(ValueError, match=f"^{re.escape(gone)}"):
        job.get_task_record(TASK_X.name)
    record_path.unlink()
    record_path.mkdir()
    message = f"{record_path} is a directory"
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        job.get_task_record(TASK_X.name, required=False)


def test_the_records_of_a_job_are_each_read_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    read_names = []
    get_task_record = Job.get_task_record

    def counted_get_task_record(
        self: Job, name: str, **options: bool
    ) -> TaskRecord | None:
        read_names.append(name)
        return get_task_record(self, name, **options)

    monkeypatch.setattr(Job, "get_task_record", counted_get_task_record)
    records = job.records()
    assert records.get(TASK_X.name) is None
    written = _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    read_names.clear()
    assert records.get(TASK_X.name) is None
    with pytest.raises(ValueError) as kept_absence:
        records[TASK_X.name]
    with pytest.raises(ValueError) as absence:
        job.get_task_record(TASK_Y.name)
    assert str(kept_absence.value) == str(absence.value).replace(
        TASK_Y.name, TASK_X.name
    )
    read_names.clear()
    later_records = job.records()
    record = later_records[TASK_X.name]
    assert record == job.get_task_record(TASK_X.name)
    assert job.get_task(record).resolved_record(record) == written
    read_names.clear()
    assert later_records.get(TASK_X.name) is record
    assert later_records.task_class(TASK_X.name) is FakeX
    assert later_records.read_all() == [record]
    assert later_records.task_names(of=FakeX) == [TASK_X.name]
    assert read_names == []
    with pytest.raises(ValueError, match="Invalid path component"):
        later_records.get(f"../{TASK_X.name}")


def test_the_records_of_a_job_are_listed_from_one_search_of_its_directory(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    records = job.records()
    assert [record.identity for record in records.read_all()] == [TASK_X]
    _run_task(job, TASK_Y, {}, lambda programs: _make_output(job, TASK_Y))
    assert [record.identity for record in records.read_all()] == [TASK_X]
    assert records.task_names(of=FakeY) == []
    assert [record.identity for record in job.records().read_all()] == [TASK_X, TASK_Y]
    assert job.task_names(of=FakeY) == [TASK_Y.name]


def test_the_records_of_a_job_keep_what_they_read_when_its_directory_is_searched(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_Y, {}, lambda programs: _make_output(job, TASK_Y))
    records = job.records()
    assert records.get(TASK_X.name) is None
    record_y = records[TASK_Y.name]
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    (job.task_dir(TASK_Y) / TaskRecord.file_name).unlink()
    assert records.read_all() == [record_y]
    assert records.task_names(of=FakeX) == []
    assert records.task_names(of=FakeY) == [TASK_Y.name]
    assert [record.identity for record in job.records().read_all()] == [TASK_X]


def test_a_task_record_that_cannot_be_read_stops_the_runs_of_its_task(
    production: MCProduction,
) -> None:
    calls: list[ProgramSession] = []

    def body(programs: ProgramSession) -> RunResult:
        calls.append(programs)
        return _make_output(job)

    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, body)
    record_path = _task(job, TASK_X).record_path
    record_path.write_text("{")
    unreadable = re.escape(f"{record_path} is not a valid JSON file")
    with pytest.raises(ValueError, match="Restore the file, or remove it"):
        _ = _task(job, TASK_X).record
    with pytest.raises(ValueError, match=unreadable):
        _ = _task(job, TASK_X).record
    with pytest.raises(ValueError, match=unreadable):
        _run_task(job, TASK_X, {}, body, force=True)
    assert len(calls) == 1
    assert job.set_aside_folders() == []


def test_the_first_task_writes_the_identity_of_the_job(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    assert json.loads(job.identity_path.read_text()) == {
        "schema": 1,
        "process": "HToBB",
        "job_id": 1,
        "seed": 10000001,
        "omphjc_version": __version__,
    }


def test_a_later_task_keeps_the_identity_file(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    job.job_dir.mkdir(parents=True)
    created = JobIdentity(
        process="HToBB", job_id=1, seed=10000001, omphjc_version="0.0.1"
    )
    created.create(job.identity_path)
    later = production.job("HToBB", 1)
    record = _run_task(later, TASK_X, {}, lambda programs: _make_output(later))
    assert record.is_done
    assert JobIdentity.read(job.identity_path).omphjc_version == "0.0.1"


def test_two_tasks_that_record_the_identity_of_a_job_at_once_both_read_all_of_it(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = production.job("HToBB", 1)
    second = production.job("HToBB", 1)
    link = os.link
    interrupted = []

    def link_after_the_other_job(source: Path, target: Path) -> None:
        if not interrupted:
            interrupted.append(target)
            second.record_identity()
        link(source, target)

    monkeypatch.setattr(os, "link", link_after_the_other_job)
    first.record_identity()
    assert interrupted == [first.identity_path]
    assert JobIdentity.read(first.identity_path) == first.identity
    assert list(first.job_dir.iterdir()) == [first.identity_path]


def test_a_replaced_identity_file_must_still_be_a_file(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.record_identity()
    job.identity_path.unlink()
    job.identity_path.mkdir()
    with pytest.raises(UnreadableFileError, match="is a directory") as refused:
        job.record_identity()
    assert refused.value.path == job.identity_path


def test_a_job_reads_its_identity_file_when_it_is_made_and_at_each_run(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    def body(programs: ProgramSession) -> RunResult:
        return RunResult()

    _run_task(production.job("HToBB", 1), TASK_X, {}, body)
    read_paths = []
    read = JobIdentity.read

    def counted_read(path: Path, **options: Any) -> JobIdentity:
        read_paths.append(path)
        return read(path, **options)

    monkeypatch.setattr(JobIdentity, "read", counted_read)
    job = production.job("HToBB", 1)
    assert read_paths == [job.identity_path]
    _run_task(job, TASK_Y, {}, body)
    _run_task(job, TASK_Z, {}, body)
    assert read_paths == [job.identity_path] * 3
    _run_task(job, TASK_Z, {}, body)
    assert read_paths == [job.identity_path] * 3


def test_every_program_gets_the_seed_of_job_json(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    identity = JobIdentity(process="HToBB", job_id=1, seed=20_000_003)
    job_dir = production.job_dir("HToBB", 1)
    job_dir.mkdir(parents=True)
    identity.create(job_dir / "job.json")
    job = production.job("HToBB", 1)
    assert (job.seed, job.identity) == (20_000_003, identity)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    launch = (job_dir / "generate-madgraph" / "launch.mg5").read_text()
    assert "set iseed 20000003" in launch and "set python_seed 20000003" in launch
    command_file = (job_dir / "shower-pythia" / "pythia.cmnd").read_text()
    assert "Random:seed = 20000003" in command_file
    card = (job_dir / "simulate-delphes" / "delphes_card.tcl").read_text()
    assert card.endswith("set RandomSeed 20000003\n")
    records = [task.record for task in job.tasks()]
    assert [record.seed for record in records if record] == [20_000_003] * 3
    assert not any("seed" in record.parameters for record in records if record)


def test_a_job_writes_its_own_seed_again_when_job_json_is_gone(
    production: MCProduction,
) -> None:
    identity = JobIdentity(process="HToBB", job_id=1, seed=20_000_003)
    identity_path = production.job_dir("HToBB", 1) / "job.json"
    identity_path.parent.mkdir(parents=True)
    identity.create(identity_path)
    job = production.job("HToBB", 1)
    identity_path.unlink()
    job.record_identity()
    assert JobIdentity.read(identity_path) == identity


def test_a_job_json_with_another_seed_written_after_the_job_was_made_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.job_dir.mkdir(parents=True)
    JobIdentity(process="HToBB", job_id=1, seed=20_000_003).write(job.identity_path)
    refusal = (
        f"{job.identity_path} was written after this job was made, with other values:"
        "\n  seed: expected 20000003, got 10000001"
        "\nRun the command again to use the job that the file identifies."
    )
    calls = []
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        _run_task(job, TASK_Y, {}, calls.append, force=True)
    assert calls == []


def _replace_seed(job: Job, seed: int) -> None:
    """Write the ``job.json`` of `job` again with another seed."""
    replace(job.identity, seed=seed).write(job.identity_path)


def test_a_job_json_replaced_between_two_runs_is_refused(
    production: MCProduction,
) -> None:
    production.job("HToBB", 1).record_identity()
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {}, _write_log(job))
    _replace_seed(job, 20_000_003)
    calls: list[ProgramSession] = []
    with pytest.raises(ValueError, match="seed: expected 20000003, got 10000001"):
        _run_task(job, TASK_Y, {}, calls.append)
    assert calls == []


def test_an_invalid_job_json_written_after_the_job_was_made_is_called_invalid(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.job_dir.mkdir(parents=True)
    _replace_seed(job, 0)
    with pytest.raises(InvalidFileError, match="seed 0, which no job can be"):
        job.record_identity()


def test_the_seed_of_a_job_cannot_be_set(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(AttributeError):
        job.seed = 42  # type: ignore[misc]
    assert job.seed == job.identity.seed


def _copy_task_alone(job: Job, target: Job) -> None:
    target.record_identity()
    shutil.copytree(job.task_dir(TASK_X), target.task_dir(TASK_X))


def _copy_without_job_json(job: Job, target: Job) -> None:
    shutil.copytree(job.job_dir, target.job_dir)
    target.identity_path.unlink()


def _copy_and_edit_job_json(job: Job, target: Job) -> None:
    shutil.copytree(job.job_dir, target.job_dir)
    _replace_seed(target, 501)


@pytest.mark.parametrize(
    "copy_job", [_copy_task_alone, _copy_without_job_json, _copy_and_edit_job_json]
)
def test_a_task_that_ran_with_another_seed_than_its_job_has_is_refused(
    production: MCProduction, tmp_path: Path, copy_job: Callable[[Job, Job], None]
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {"events": 10}, _write_log(job))
    source = edited_catalogue(
        tmp_path / "source", "seed_offset: 10000000", "seed_offset: 500"
    )
    other = MCProduction.init("other", source, project_dir=tmp_path / "other")
    other.specify_jobs("HToBB", [1])
    copy_job(job, other.job("HToBB", 1))
    copied_job = other.job("HToBB", 1)
    assert copied_job.seed == 501
    record_path = copied_job.task_dir(TASK_X) / "task.json"
    refusal = (
        f"{record_path} is the record of a task that ran with the seed 10000001, "
        "but the seed of its job is 501.\nRestore the job.json that has the seed "
        "10000001, or remove the directory of the task and run it again."
    )
    calls: list[ProgramSession] = []
    requests: list[Callable[[], object]] = [
        lambda: _run_task(copied_job, TASK_X, {"events": 10}, calls.append),
        lambda: _run_task(copied_job, TASK_X, {"events": 9}, calls.append, force=True),
        copied_job.tasks,
        copied_job.task_statuses,
        lambda: copied_job.get_task(job.get_task_record(TASK_X.name)),
        lambda: Task.read(record_path),
    ]
    for request in requests:
        with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
            request()
    assert calls == []
    shutil.copy(job.identity_path, copied_job.identity_path)
    assert other.job("HToBB", 1).tasks()[0].status is TaskStatus.DONE


def test_a_job_json_written_with_a_task_after_the_job_was_made_is_named(
    production: MCProduction,
) -> None:
    earlier_job = production.job("HToBB", 1)
    earlier_job.job_dir.mkdir(parents=True)
    _replace_seed(earlier_job, 20_000_003)
    job = production.job("HToBB", 1)
    record = _run_task(job, TASK_X, {"events": 10}, _write_log(job))
    advice = "Run the command again to use the job that the file identifies."
    with pytest.raises(ValueError, match=f"{re.escape(advice)}$"):
        _run_task(earlier_job, TASK_X, {"events": 10}, _write_log(earlier_job))
    assert job.get_task_record(TASK_X.name).runs == record.runs


def test_a_directory_of_another_job_is_refused(production: MCProduction) -> None:
    job_dir = production.job_dir("HToBB", 1)
    job_dir.mkdir(parents=True)
    JobIdentity(process="HToGG", job_id=3, seed=5).write(job_dir / "job.json")
    refusal = (
        f'{job_dir / "job.json"} identifies job 3 of the process "HToGG", whose '
        "directory is named HToGG/job_3.\nName the directory HToGG/job_3 again, or "
        "remove it."
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(refusal)}$"):
        production.job("HToBB", 1)


def test_a_project_makes_a_job_again_from_its_process_and_job_number(
    production: MCProduction,
) -> None:
    job = production.job("TTBar", 3)
    _run_task(job, TASK_X, {"events": 10}, _write_log(job))
    read_job = MCProduction(production.project_dir).job("TTBar", 3)
    assert read_job == job
    assert read_job.project == production
    assert (read_job.spec, read_job.job_id, read_job.seed) == (job.spec, 3, job.seed)
    assert read_job.tasks() == [FakeX(job, given_parameters={"events": 10})]


def test_a_task_is_read_back_from_its_record_file(
    mg5_path: Path, production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    read_task = Task.read(task.record_path)
    assert type(read_task) is MadGraphGeneration
    assert read_task == task
    assert read_task.record == task.record
    assert read_task.job.project == production
    assert MadGraphGeneration.read(task.record_path) == task
    monkeypatch.chdir(task.task_dir)
    assert Task.read(Path("task.json")) == task
    other_class = (
        "task.json is the record of a MadGraphGeneration, not of a PythiaShower"
        ".\nRead it with MadGraphGeneration.read or Task.read.$"
    )
    with pytest.raises(ValueError, match=other_class):
        PythiaShower.read(task.record_path)
    record_path = job.task_dir(TASK_X) / "task.json"
    with pytest.raises(MissingFileError, match=f"^{re.escape(str(record_path))} "):
        Task.read(record_path)
    record_path.mkdir(parents=True)
    with pytest.raises(FileReadError, match=f"^{re.escape(str(record_path))} is a"):
        Task.read(record_path)
    record_path.rmdir()
    record_path.symlink_to(record_path)
    with pytest.raises(OSError) as loop:
        record_path.stat()
    message = f"{record_path} cannot be read ({loop.value.strerror})"
    with pytest.raises(FileReadError, match=f"^{re.escape(message)}$"):
        Task.read(record_path)


def test_a_task_is_read_back_only_while_its_job_is_specified(
    mg5_path: Path, production: MCProduction
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    task.run()
    shutil.rmtree(production.project_dir / "specifications" / "HToBB")
    refusal = (
        'Job 1 of the process "HToBB" is not specified in the project "test".\n'
        "Specify it first:\n"
        f"    omphjc job specify HToBB --jobs 1 --project-dir {production.project_dir}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        Task.read(task.record_path)
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        Job(MCProduction(production.project_dir), "HToBB", 1)
    MCProduction(production.project_dir).specify_jobs("HToBB", [1])
    assert Task.read(task.record_path) == task


def test_a_record_is_read_only_where_its_project_keeps_it(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _run_task(job, TASK_X, {"events": 10}, _write_log(job))
    record_name = Path(TASK_X.name) / "task.json"
    assert Task.read(job.job_dir / record_name) == _task(
        job, TASK_X, given_parameters={"events": 10}
    )

    outside_dir = tmp_path_factory.mktemp("outside") / "HToBB" / "job_1"
    shutil.copytree(job.job_dir, outside_dir)
    not_in_a_project = (
        f"{outside_dir / record_name} is not in a project: neither it nor a "
        "directory above it holds a project.json"
    )
    with pytest.raises(NotAProjectError, match=f"^{re.escape(not_in_a_project)}$"):
        Task.read(outside_dir / record_name)

    kept_elsewhere = (
        "task.json is the record of the task x-fake of job 1 of HToBB, which its "
        f"project keeps in {job.task_dir(TASK_X)}.\nMove the directory back there, "
        "or read the record that is there."
    )
    for copied_dir in (
        job.job_dir.with_name("job_4"),
        tmp_path / "copies" / "HToBB" / "job_1",
    ):
        shutil.copytree(job.job_dir, copied_dir)
        with pytest.raises(FileReadError, match=f"{re.escape(kept_elsewhere)}$"):
            Task.read(copied_dir / record_name)

    unknown_path = tmp_path / "HToTauTau" / "job_1" / record_name
    unknown_path.parent.mkdir(parents=True)
    record = json.loads((job.job_dir / record_name).read_text())
    unknown_path.write_text(json.dumps({**record, "process": "HToTauTau"}))
    with pytest.raises(KeyError, match="unknown process 'HToTauTau'; choose from"):
        Task.read(unknown_path)


def test_a_job_refuses_the_record_of_a_task_of_another_job(
    production: MCProduction,
) -> None:
    first_job = production.job("HToBB", 1)
    _run_task(first_job, TASK_X, {"events": 10}, _write_log(first_job))
    second_job = production.job("HToBB", 2)
    second_job.record_identity()
    shutil.copytree(first_job.task_dir(TASK_X), second_job.task_dir(TASK_X))
    other_job = (
        "task.json is the record of a task of job 1 of HToBB, but it is in the "
        "directory of job 2 of HToBB.\nMove it back to its job, or remove it and "
        "run the task again."
    )
    with pytest.raises(FileReadError, match=f"{re.escape(other_job)}$"):
        second_job.tasks()
    with pytest.raises(FileReadError, match=f"{re.escape(other_job)}$"):
        _ = _task(second_job, TASK_X).record
    assert production.task("HToBB", 1, TASK_X.name) == _task(
        first_job, TASK_X, given_parameters={"events": 10}
    )


def test_two_jobs_are_equal_when_they_have_one_directory(
    tmp_path: Path, production: MCProduction
) -> None:
    job = production.job("HToBB", 1)
    assert job == production.job("HToBB", 1)
    assert hash(job) == hash(production.job("HToBB", 1))
    assert job != production.job("HToBB", 2)
    elsewhere = MCProduction.init(
        "elsewhere", catalogue_path(), project_dir=tmp_path / "elsewhere"
    )
    elsewhere.specify_jobs("HToBB", [1])
    assert job != elsewhere.job("HToBB", 1)
    assert repr(job) == f"Job('HToBB', 1, job_dir={str(job.job_dir)!r})"
    assert FakeX(job) == FakeX(production.job("HToBB", 1))
    assert FakeX(job) != FakeX(production.job("HToBB", 2))
    assert FakeX(job) != FakeX(job, tag="tune-a")


def test_identities_differ_by_process_job_number_and_seed() -> None:
    identity = JobIdentity(process="HToBB", job_id=1, seed=10000001)
    same = JobIdentity(process="HToBB", job_id=1, seed=10000001, omphjc_version="0.0.1")
    assert identity.differences(same) == []
    other = JobIdentity(process="HToBB", job_id=2, seed=10000002)
    assert identity.differences(other) == [
        Difference("job_id", expected="2", actual="1"),
        Difference("seed", expected="10000002", actual="10000001"),
    ]


def test_a_job_directory_removed_during_a_task_is_not_recreated(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)

    def remove_then_finish(programs: ProgramSession) -> RunResult:
        shutil.rmtree(job.job_dir)
        return _make_output(job)

    unrecorded = (
        "The outcome of the x-fake task is not recorded: "
        f"{job.identity_path} does not exist"
    )
    with pytest.raises(MissingFileError, match=f"^{re.escape(unrecorded)}$"):
        _run_task(job, TASK_X, {}, remove_then_finish)
    assert not job.identity_path.exists()

    def remove_then_fail(programs: ProgramSession) -> RunResult:
        shutil.rmtree(job.job_dir)
        raise RuntimeError("the program stopped")

    with pytest.raises(MissingFileError, match="is not recorded") as failure:
        _run_task(production.job("HToBB", 1), TASK_X, {}, remove_then_fail)
    assert isinstance(failure.value.__context__, RuntimeError)
    assert not job.job_dir.exists()


def _assert_recorded_as_failed(task: Task, message: str) -> None:
    """Assert that the latest run of `task` is recorded as failed with `message`."""
    record = task.record
    assert record is not None and record.result is None
    assert record.latest_run.status is RunStatus.FAILED
    assert record.latest_run.message == message


@pytest.mark.parametrize(
    ("text", "error_class", "message"),
    [
        # Fingerprinting this output would raise an error of JSONFile.
        ("not JSON", ValueError, "the run is refused"),
        ("", FileNotFoundError, "did not make its output out"),
    ],
)
def test_a_task_validates_a_run_once_its_outputs_are_there(
    production: MCProduction, text: str, error_class: type[Exception], message: str
) -> None:
    class Writer(Task):
        """A task that writes a text, and refuses a run that wrote another than {}."""

        stage: ClassVar[Stage] = X_STAGE
        tool: ClassVar[str] = "writer"

        text: str = run_option(default="{}")

        def produces(self) -> dict[str, TaskFile]:
            return {"out": self._output(JSONFile, "out.json")}

        def execute(self, programs: ProgramSession) -> None:
            if self.text:
                self.outputs["out"].path.write_text(self.text)

        def validate_execution(self, programs: ProgramSession) -> None:
            if self.outputs["out"].path.read_text() != "{}":
                raise ValueError("the run is refused")

    job = production.job("HToBB", 1)
    refused = Writer(job, text=text)
    with pytest.raises(error_class, match=message) as refusal:
        refused.run()
    _assert_recorded_as_failed(refused, str(refusal.value))
    assert Writer(job).run().is_done


def test_a_run_whose_output_is_in_no_base_directory_is_recorded_as_failed(
    production: MCProduction, tmp_path_factory: pytest.TempPathFactory
) -> None:
    job = production.job("HToBB", 1)
    outside_path = tmp_path_factory.mktemp("elsewhere") / "out.txt"

    class ElsewhereWriter(Task):
        """A task whose only output is outside its project."""

        stage: ClassVar[Stage] = X_STAGE
        tool: ClassVar[str] = "elsewhere"

        def produces(self) -> dict[str, TaskFile]:
            return {"out": TaskFile(task=self.name, path=outside_path, format=TextFile)}

        def execute(self, programs: ProgramSession) -> None:
            outside_path.write_text("made")

    def in_no_base(task_name: str) -> str:
        return re.escape(
            f'The result of the task "{task_name}" cannot be recorded: '
            f"{outside_path} is in none of the base directories"
        )

    with pytest.raises(ValueError, match=in_no_base("x-elsewhere")) as refusal:
        ElsewhereWriter(job).run()
    _assert_recorded_as_failed(ElsewhereWriter(job), str(refusal.value))

    def made_elsewhere(programs: ProgramSession) -> RunResult:
        outside_path.write_text("made again")
        output = TaskFile(task="x-fake", path=outside_path, format=TextFile)
        return RunResult(outputs={"out": output.fingerprinted()})

    with pytest.raises(ValueError, match=in_no_base("x-fake")) as refusal:
        _run_task(job, TASK_X, {}, made_elsewhere)
    _assert_recorded_as_failed(_task(job, TASK_X), str(refusal.value))


def test_a_run_whose_output_is_not_fingerprinted_is_recorded_as_failed(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)

    def made_unfingerprinted(programs: ProgramSession) -> RunResult:
        output = _make_output(job).outputs["out"]
        return RunResult(outputs={"out": replace(output, fingerprint=None)})

    unfingerprinted = (
        'The result of the task "x-fake" cannot be recorded: the record of '
        "out.txt must hold its size and its fingerprint"
    )
    with pytest.raises(ValueError, match=re.escape(unfingerprinted)) as refusal:
        _run_task(job, TASK_X, {}, made_unfingerprinted)
    _assert_recorded_as_failed(_task(job, TASK_X), str(refusal.value))


def test_a_run_whose_metadata_json_cannot_write_is_recorded_as_failed(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)

    def made_with_a_set(programs: ProgramSession) -> RunResult:
        return replace(_make_output(job), metadata={"bins": {1, 2}})

    unwritable = (
        'The result of the task "x-fake" cannot be recorded: '
        "Object of type set is not JSON serializable"
    )
    with pytest.raises(ValueError, match=re.escape(unwritable)):
        _run_task(job, TASK_X, {}, made_with_a_set)
    _assert_recorded_as_failed(_task(job, TASK_X), unwritable)


def test_an_identity_file_that_cannot_be_read_is_refused(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    job.job_dir.mkdir(parents=True)
    job.identity_path.write_text('{"schema": 99}')
    with pytest.raises(ValueError, match="schema 99; .* reads schema 1"):
        production.job("HToBB", 1)
    job.identity_path.write_text('{"schema": 1, "process": "HToBB"}')
    invalid_content = "job.json has invalid content"
    with pytest.raises(FileReadError, match=invalid_content) as refusal:
        production.job("HToBB", 1)
    assert refusal.value.remedy is None
    job.identity_path.write_text("not json")
    with pytest.raises(ValueError, match="job.json is not a valid JSON file"):
        _run_task(job, TASK_X, {}, lambda programs: _make_output(job))


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("process", 5, "a string"),
        ("job_id", "1", "an integer"),
        ("job_id", 1.0, "an integer"),
        ("job_id", True, "an integer"),
        ("seed", "10000001", "an integer"),
    ],
)
def test_an_identity_file_with_a_value_of_another_type_is_refused(
    production: MCProduction, key: str, value: Any, expected: str
) -> None:
    job = production.job("HToBB", 1)
    job.record_identity()
    record = json.loads(job.identity_path.read_text())
    job.identity_path.write_text(json.dumps({**record, key: value}))
    refusal = (
        f"{job.identity_path} has invalid content: `{key}` must be {expected}, "
        f"got {value!r}"
    )
    with pytest.raises(FileReadError, match=f"^{re.escape(refusal)}$"):
        production.job("HToBB", 1)
    with pytest.raises(FileReadError, match=f"^{re.escape(refusal)}$"):
        production.jobs()


def test_generate_records_what_madgraph_made(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("TTBar", 3)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    record = task.run()
    assert task.record == record
    assert record.is_done
    assert record.parameters == _generation_parameters(job, 10)
    metadata = record.result.metadata
    assert metadata["n_events"] == 10000
    assert metadata["madgraph_version"] == "3.5.7"
    assert metadata["cross_section_pb"] == pytest.approx(1.052824254921272)
    assert metadata["cross_section_error_pb"] == pytest.approx(2.3983749989e-3)
    assert record.latest_run.usage["wall_seconds"] > 0
    assert (
        record.latest_run.usage["cpu_seconds"] >= 0
        and record.latest_run.usage["peak_memory_mib"] > 0
    )
    lhe_path = job.job_dir / (
        "generate-madgraph/process/Events/run_01_decayed_1/unweighted_events.lhe.gz"
    )
    assert lhe_path.is_file()
    assert record.result.outputs[EVENTS_OUTPUT] == TaskFile(
        task="generate-madgraph",
        path=lhe_path,
        fingerprint=LHEFile.read(lhe_path).fingerprint(),
        n_bytes=lhe_path.stat().st_size,
        output=EVENTS_OUTPUT,
    )
    log = task.log_path(record.latest_run.run_id).read_text()
    assert "process.mg5" in log and "launch.mg5" in log and "MadGraph done" in log
    cards_dir = job.job_dir / "generate-madgraph" / "process" / "Cards"
    assert record.outputs["proc_card"] == _fingerprinted(
        "generate-madgraph", "proc_card", cards_dir / "proc_card_mg5.dat", ProcCard
    )
    assert set(record.outputs) == {EVENTS_OUTPUT, "proc_card", "run_card", "param_card"}
    assert record.outputs["run_card"] == _fingerprinted(
        "generate-madgraph", "run_card", cards_dir / "run_card.dat", RunCard
    )
    madspin_card_path = job.spec.resolved_path("madgraph.madspin_card")
    assert (cards_dir / "madspin_card.dat").read_text() == madspin_card_path.read_text()
    assert record.input_fingerprints == {
        MADSPIN_CARD_INPUT: MadSpinCard.read(madspin_card_path).fingerprint()
    }
    assert record.inputs[MADSPIN_CARD_INPUT].task is None
    assert "cards" not in metadata
    launch = (job.job_dir / "generate-madgraph" / "launch.mg5").read_text().splitlines()
    assert "set iseed 3" in launch and "set python_seed 3" in launch
    stamp = read_stamp(task.task_dir)
    assert stamp is not None
    assert stamp.owner == "generate-madgraph"
    assert stamp.details == {"process": "TTBar"}
    assert set(stamp.artifacts) == {"process", "process.mg5", "launch.mg5"}


def test_a_warning_made_an_error_leaves_an_accepted_input_unrecorded(
    production: MCProduction, mg5_path: Path, tmp_path: Path
) -> None:
    job = production.job("TTBar", 1)
    version_path = tmp_path / "madgraph" / "VERSION"
    version_path.parent.mkdir()
    version_path.write_text("version = 3.1.1\n")
    paths = {"madgraph": mg5_path}
    task = MadGraphGeneration(job, n_events=10, program_paths=paths)
    task.run()
    written = task.record_path.read_bytes()
    card_path = tmp_path / "madspin_card.dat"
    card_text = job.spec.resolved_path("madgraph.madspin_card").read_text()
    card_path.write_text(
        card_text.replace("max_weight_ps_point 400", "max_weight_ps_point 100")
    )
    version_path.write_text("version = 3.8.1\n")
    changed = MadGraphGeneration(
        job,
        n_events=10,
        input_paths={MADSPIN_CARD_INPUT: card_path},
        program_paths=paths,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", SoftwareVersionWarning)
        with pytest.raises(SoftwareVersionWarning):
            changed.run(accept_input=True)
    assert task.record_path.read_bytes() == written
    with pytest.warns(SoftwareVersionWarning):
        accepted = changed.run(accept_input=True)
    assert MADSPIN_CARD_INPUT in accepted.accepted


def test_generate_imports_a_vendored_model_from_a_copy(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToWW4Q", 1)
    model_dir = model_directory(job.spec.madgraph, base_dir=job.spec.base_dir)
    original = sorted(path.name for path in model_dir.iterdir())
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    assert task.artifacts == ("process", "process.mg5", "launch.mg5", "models")
    record = task.run()
    assert record.input_fingerprints == {
        MODEL_INPUT: UFOModel.read(model_dir).fingerprint()
    }
    copy_dir = task.task_dir.resolve() / "models" / "heft"
    process_script = (task.task_dir / "process.mg5").read_text()
    assert f"import model {copy_dir}-ckm" in process_script
    assert (copy_dir / "py3_model.pkl").is_file()
    assert sorted(path.name for path in model_dir.iterdir()) == original
    assert UFOModel.read(copy_dir) == UFOModel.read(model_dir)
    stamp = read_stamp(task.task_dir)
    assert stamp is not None and "models" in stamp.artifacts


@pytest.mark.parametrize(
    ("process", "input_name", "config_path"),
    [
        pytest.param(
            "HToBB", MODEL_INPUT, "config/models/heft", id="a folder under a link"
        ),
        pytest.param(
            "TTBar",
            MADSPIN_CARD_INPUT,
            "config/madspin/TTBar.dat",
            id="a file that is a link",
        ),
    ],
)
def test_generate_reads_a_linked_file_of_the_configuration_in_the_project(
    process: str, input_name: str, config_path: str, tmp_path: Path, mg5_path: Path
) -> None:
    source_dir = export_config(tmp_path / "source").resolve()
    production = MCProduction.init(
        "dev", source_dir / "jetclass.yaml", project_dir=tmp_path / "dev", symlink=True
    )
    production.specify_jobs(process, [1])
    job = production.job(process, 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    assert task.inputs[input_name].path == production.project_dir / config_path
    assert not (task.task_dir / "inputs").exists()
    written = json.loads(task.record_path.read_text())["inputs"][input_name]
    assert (written["base"], written["path"]) == ("project", config_path)


def test_generate_runs_without_madspin_when_the_process_switches_it_off(
    tmp_path: Path, mg5_path: Path
) -> None:
    catalogue = edited_catalogue(
        tmp_path / "config",
        "      madspin_card: madspin/TTBar.dat\n",
        "      madspin_card: madspin/TTBar.dat\n      enable_madspin: false\n",
    )
    production = MCProduction.init("off", catalogue, project_dir=tmp_path / "off")
    production.specify_jobs("TTBar", [1])
    task = MadGraphGeneration(
        production.job("TTBar", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    assert task.job.spec.madgraph.madspin_card is not None
    assert not task.uses_madspin
    record = task.run()
    assert record.outputs[EVENTS_OUTPUT].path.parent.name == "run_01"
    assert not (task.task_dir / "process" / "Cards" / "madspin_card.dat").exists()
    assert record.input_fingerprints == {}


@pytest.mark.parametrize("n_cores", [2, None])
def test_generate_runs_madgraph_on_the_requested_cores(
    production: MCProduction, mg5_path: Path, n_cores: int | None
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job, n_events=10, n_cores=n_cores, program_paths={"madgraph": mg5_path}
    )
    record = task.run()
    expected = available_cores() if n_cores is None else n_cores
    configuration_path = task.task_dir / "process" / "Cards" / "me5_configuration.txt"
    assert configuration_path.read_text().splitlines()[-2:] == [
        "run_mode = 2",
        f"nb_core = {expected}",
    ]
    assert record.result.metadata["n_cores"] == expected
    rerun = MadGraphGeneration(
        job, n_events=10, n_cores=expected + 1, program_paths={"madgraph": mg5_path}
    ).run()
    assert rerun == record


def test_generate_raises_the_open_file_limit_while_madgraph_runs(
    production: MCProduction, mg5_path: Path, low_open_file_limit: int
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    record = task.run()
    log = task.log_path(record.latest_run.run_id).read_text()
    line = next(line for line in log.splitlines() if line.startswith("open files"))
    assert int(line.split()[-1]) > low_open_file_limit


def test_generation_keeps_its_selection_when_catalogue_defaults_change(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job, n_events=10, run_card={"ptj": 25}, program_paths={"madgraph": mg5_path}
    )
    original = task.input_path(MODEL_INPUT)
    assert original is not None
    job.spec = replace(job.spec, madgraph=production.processes["TTBar"].madgraph)
    assert MadGraphGeneration(job, n_events=10).uses_madspin
    assert not task.uses_madspin
    assert task.input_path(MODEL_INPUT) == original
    record = task.run()
    assert record.parameters["uses_madspin"] is False
    assert record.outputs[EVENTS_OUTPUT].path.parent.name == "run_01"
    assert "madspin=OFF" in (task.task_dir / "launch.mg5").read_text()

    job.spec = replace(job.spec, madgraph=None)
    reopened = job.get_task(task.name)
    assert reopened.parameters == task.parameters
    assert reopened.input_path(MODEL_INPUT) == original
    assert reopened.run() == record
    with pytest.raises(ValueError, match="no MadGraph configuration"):
        MadGraphGeneration(job, n_events=10)


def test_a_generation_can_supply_the_whole_process_without_catalogue_defaults(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    config = job.spec.madgraph
    job.spec = replace(job.spec, madgraph=None)
    process = MadGraphProcess(model="sm", generate=("p p > z",))
    task = MadGraphGeneration(
        job, n_events=10, process=process, program_paths={"madgraph": mg5_path}
    )
    assert task.run_card == {} and not task.uses_madspin
    assert task.input_path(MODEL_INPUT) is None
    record = task.run()
    assert record.run_options["input_defaults"] == {}
    job.spec = replace(job.spec, madgraph=config)
    restored = job.get_task(task.name)
    assert restored.parameters == record.parameters
    assert restored.input_path(MODEL_INPUT) is None
    assert replace(task, run_card=Replace({"ptj": 25})).run_card == {"ptj": 25}


def test_madspin_and_detector_card_locations_survive_reopening(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("TTBar", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    card = generation.input_path(MADSPIN_CARD_INPUT)
    assert card is not None
    generation.run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    detector = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    detector_card = detector.input_path(DETECTOR_CARD_INPUT)
    detector.run()
    job.spec = replace(
        job.spec, madgraph=None, delphes=replace(job.spec.delphes, detector_card=None)
    )
    reopened = job.get_task(generation.name)
    assert reopened.input_path(MADSPIN_CARD_INPUT) == card
    assert reopened.outputs[EVENTS_OUTPUT].path.parent.name == "run_01_decayed_1"
    assert job.get_task(detector.name).input_path(DETECTOR_CARD_INPUT) == detector_card


def test_explicit_madspin_selects_the_output_and_requires_a_card(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(ValueError, match="madspin_card"):
        MadGraphGeneration(job, n_events=10, uses_madspin=True)
    card = production.processes["TTBar"].resolved_path("madgraph.madspin_card")
    task = MadGraphGeneration(
        job, n_events=10, uses_madspin=True, input_paths={MADSPIN_CARD_INPUT: card}
    )
    assert task.outputs[EVENTS_OUTPUT].path.parent.name == "run_01_decayed_1"
    task.prepare()
    assert task.inputs[MADSPIN_CARD_INPUT].path == card


def test_a_generation_writes_its_scripts_from_its_parameters(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job,
        n_events=10,
        process=MadGraphProcess(
            model="heft",
            define=("p = g u d",),
            generate=("p p > h", "p p > h j"),
        ),
        run_card={"ptj": 25.0},
        program_paths={"madgraph": mg5_path},
    )
    assert job.spec.madgraph.process.jet_count == 0
    assert task.process.jet_count == 1
    assert job.spec.madgraph.run_card["ptj"] == 0.1
    assert task.run_card["ptj"] == 25.0
    record = task.run()
    process_lines = (task.task_dir / "process.mg5").read_text().splitlines()
    assert process_lines[1:4] == [
        "define p = g u d",
        "generate p p > h",
        "add process p p > h j",
    ]
    commands = (task.task_dir / "launch.mg5").read_text().splitlines()
    assert "set ptj 25.0" in commands
    assert "set etaj 5.0" in commands
    assert "set ebeam1 6500.0" in commands
    assert record.parameters["process"] == {
        "model": "heft",
        "define": ["p = g u d"],
        "generate": ["p p > h", "p p > h j"],
    }
    expected = MadGraphGeneration(job, n_events=10).parameters["run_card"]
    assert record.parameters["run_card"] == {**expected, "ptj": 25.0}
    assert job.get_task(task.name) == task
    assert replace(task, run_card=dict(task.run_card)).run() == record


def test_generation_refuses_an_extended_process_before_recording_a_run(
    production: MCProduction, mg5_path: Path
) -> None:
    class ExtendedProcess(MadGraphProcess):
        source: Path

    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job,
        n_events=2,
        process=ExtendedProcess(
            model="heft", generate=("p p > h",), source=Path("extra.card")
        ),
        program_paths={"madgraph": mg5_path},
    )
    with pytest.raises(
        TypeError, match="Cannot record ExtendedProcess as MadGraphProcess"
    ):
        task.run()
    assert not task.record_path.exists()


def test_a_generation_made_from_its_record_takes_the_values_that_it_ran_with(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    given = MadGraphGeneration(
        job,
        n_events=10,
        process=replace(job.spec.madgraph.process, generate=("p p > h",)),
        program_paths={"madgraph": mg5_path},
    )
    record = given.run()
    reopened = MadGraphGeneration.from_record(job, record)
    assert reopened.process.generate == ("p p > h",)
    assert isinstance(reopened.process, MadGraphProcess)
    assert record.parameters["process"]["generate"] == ["p p > h"]
    assert not {"model", "define", "generate"} & record.parameters.keys()
    flat = dict(record.parameters)
    flat.update(flat.pop("process"))
    with pytest.raises(
        ValueError, match="parameters.*lacks the required key .process."
    ):
        MadGraphGeneration.from_record(job, replace(record, given_parameters=flat))
    incomplete = dict(record.parameters["process"])
    del incomplete["define"]
    partial = replace(
        record, given_parameters={**record.parameters, "process": incomplete}
    )
    with pytest.raises(
        ValueError, match=r"parameters\.given\.process.*required key .define."
    ):
        MadGraphGeneration.from_record(job, partial)
    damaged = {**record.parameters["process"], "model": "a/b"}
    invalid = replace(
        record, given_parameters={**record.parameters, "process": damaged}
    )
    with pytest.raises(ValueError, match=r"parameters\.given\.process\.model"):
        MadGraphGeneration.from_record(job, invalid)
    assert MadGraphGeneration(job, n_events=10).process is job.spec.madgraph.process
    refusal = "process.generate: expected ['p p > h'], got ['p p > ve ve~ h, h > b b~']"
    with pytest.raises(ValueError, match=re.escape(refusal)):
        MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()


def test_a_quoted_numeric_cut_reuses_the_generation(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job,
        n_events=10,
        run_card={"ickkw": "1d0", "xqcut": "3D1"},
        program_paths={"madgraph": mg5_path},
    )
    record = generation.run()
    assert record.parameters["run_card"]["ickkw"] == 1
    assert record.parameters["run_card"]["xqcut"] == 30
    assert MadGraphGeneration(job, n_events=10).run() == record


def test_a_generation_tells_a_recorded_boolean_from_a_number(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    flagged = {**job.spec.madgraph.run_card, "use_syst": True}
    MadGraphGeneration(
        job, n_events=10, run_card=flagged, program_paths={"madgraph": mg5_path}
    ).run()
    numbered = {**job.spec.madgraph.run_card, "use_syst": 1}
    refusal = "run_card.use_syst: expected True, got 1"
    with pytest.raises(ValueError, match=re.escape(refusal)):
        MadGraphGeneration(
            job, n_events=10, run_card=numbered, program_paths={"madgraph": mg5_path}
        ).run()


@pytest.mark.parametrize(
    ("fields", "refusal"),
    [
        (
            {"process": {"model": "sm", "generate": ()}},
            "`process.generate` must hold at least one process line, got ()",
        ),
        (
            {"process": {"model": "a/b", "generate": ["p p > h"]}},
            "`process.model` must be a name of letters, digits and '_'",
        ),
        (
            {"process": {"model": "aux", "generate": ["p p > h"]}},
            'Invalid `process.model` "aux"',
        ),
        ({"run_card": {"pt_min_pdg": {"x": 1}}}, "`run_card.pt_min_pdg` must map PDG"),
        ({"run_card": {"ickkw": "1/1"}}, "`run_card.ickkw` must be a number"),
        ({"run_card": {"NEVENTS": 10}}, "`run_card.NEVENTS` is set by --events"),
        ({"run_card": {"iseed ": 9}}, '`run_card."iseed "` must be a setting name'),
        ({"run_card": {" nevents": 7}}, '`run_card." nevents"` must be a setting name'),
        ({"run_card": {"python_seed\t": 3}}, "must be a setting name"),
        (
            {"run_card": {"ptj": "10\nset nevents 7"}},
            "`run_card.ptj` must be on one line",
        ),
        (
            {"run_card": {"ptj": "10\rset iseed 9"}},
            "`run_card.ptj` must be on one line",
        ),
        ({"run_card": {"ICKKW": 2}}, "`run_card.ICKKW` must be 0 or 1, got 2"),
        (
            {"run_card": Replace({"ickkw": -1})},
            "`run_card.ickkw` must be 0 or 1, got -1",
        ),
        ({"run_card": {"iseed": 7}}, "`run_card.iseed` is set by the seed of the job"),
        (
            {"run_card": {"Python_Seed": 7}},
            "`run_card.Python_Seed` is set by the seed of the job",
        ),
        (
            {"run_card": {"XQCUT": 20, "xqcut": 30}},
            "`run_card` must use one spelling for each name, but has "
            "'XQCUT' and 'xqcut'",
        ),
    ],
)
def test_a_generation_refuses_a_parameter_that_madgraph_cannot_read(
    production: MCProduction, fields: dict[str, Any], refusal: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(refusal)):
        MadGraphGeneration(production.job("HToBB", 1), n_events=10, **fields)


def test_a_generation_reads_the_names_of_its_run_card_in_lower_case(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    run_card = {"XQCut": 20, "pt_max_PDG": types.MappingProxyType({25: 450})}
    task = MadGraphGeneration(job, n_events=10, run_card=run_card)
    defaults = MadGraphGeneration(job, n_events=10).run_card
    assert task.run_card == {**defaults, "xqcut": 20, "pt_max_pdg": {25: 450.0}}


def test_changing_one_cut_of_a_run_card_keeps_the_others(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    cuts = {"pt_min_pdg": {6: 20, 25: 50}}
    task = MadGraphGeneration(job, n_events=10, run_card=cuts)
    changed = replace(task, run_card=task.run_card | {"pt_min_pdg": {25: 80}})
    assert changed.run_card == {**task.run_card, "pt_min_pdg": {6: 20.0, 25: 80.0}}
    with pytest.raises(TypeError):
        task.run_card["pt_min_pdg"][25] = 80


@pytest.mark.parametrize("mapping", [dict, Replace])
def test_a_shower_refuses_two_spellings_of_one_setting(
    production: MCProduction, mapping: type[Mapping[str, int]]
) -> None:
    refusal = (
        "`settings` must use one spelling for each name, but has "
        "'Tune:pp' and 'tune:pp'"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PythiaShower(
            production.job("HToBB", 1),
            settings=mapping({"Tune:pp": 14, "tune:pp": 5}),
        )


def test_generate_keeps_a_finished_run_unless_forced(
    mg5_path: Path, tmp_path: Path, production: MCProduction
) -> None:
    first = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    logs_dir = tmp_path / "HToBB" / "job_1" / "generate-madgraph" / "logs"
    first_log = f"{first.latest_run.run_id}.log"
    assert [path.name for path in logs_dir.iterdir()] == [first_log]
    assert (
        MadGraphGeneration(
            production.job("HToBB", 1),
            n_events=10,
            program_paths={"madgraph": mg5_path},
        ).run()
        == first
    )
    assert [path.name for path in logs_dir.iterdir()] == [first_log]
    with pytest.raises(ValueError, match="n_events: expected 10, got 20"):
        MadGraphGeneration(
            production.job("HToBB", 1),
            n_events=20,
            program_paths={"madgraph": mg5_path},
        ).run()
    again = MadGraphGeneration(
        production.job("HToBB", 1), n_events=20, program_paths={"madgraph": mg5_path}
    ).run(force=True)
    assert again.is_done
    assert again.parameters == _generation_parameters(production.job("HToBB", 1), 20)
    assert len(again.runs) == 1
    assert [path.name for path in logs_dir.iterdir()] == [
        f"{again.latest_run.run_id}.log"
    ]


@pytest.mark.parametrize(
    ("failing", "error_class", "error"),
    [
        ("output", ProgramError, "MadGraph wrote no process directory"),
        ("launch", FileNotFoundError, "did not make its output events"),
    ],
)
def test_a_failed_madgraph_run_is_recorded_and_retried(
    production: MCProduction,
    mg5_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
    error_class: type[Exception],
    error: str,
) -> None:
    monkeypatch.setenv("FAKE_MG5_FAIL", failing)
    with pytest.raises(error_class, match=error) as raised:
        MadGraphGeneration(
            production.job("HToBB", 1),
            n_events=10,
            program_paths={"madgraph": mg5_path},
        ).run()
    assert f"Command {failing} interrupted" in str(raised.value)
    (task,) = production.job("HToBB", 1).tasks()
    record = task.record
    assert record is not None
    assert (
        record.latest_run.status == "failed" and record.latest_run.finished is not None
    )
    assert record.latest_run.message is not None and error in record.latest_run.message
    monkeypatch.delenv("FAKE_MG5_FAIL")
    done = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    assert done.is_done
    assert done.latest_run.set_aside is None
    failed_run, done_run = done.runs
    assert failed_run.run_id != done_run.run_id
    logs_dir = tmp_path / "HToBB" / "job_1" / "generate-madgraph" / "logs"
    for run in done.runs:
        assert (logs_dir / f"{run.run_id}.log").is_file()


@pytest.mark.parametrize(
    ("ignored", "difference"),
    [
        ("set xqcut 30.0", "run_card.xqcut: expected 30.0, got 0.0"),
        ("set ptjj 20.0", "missing run_card.ptjj: 20.0"),
        ("add process p p > ve ve~ j j @1", "missing process: p p > ve ve~ j j @1"),
    ],
)
def test_a_generation_fails_when_madgraph_used_other_values(
    production: MCProduction,
    mg5_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ignored: str,
    difference: str,
) -> None:
    generation = MadGraphGeneration(
        production.job("ZJetsToNuNu", 1),
        n_events=10,
        run_card={"ptjj": 20.0},
        program_paths={"madgraph": mg5_path},
    )
    monkeypatch.setenv("FAKE_MG5_IGNORED", ignored)
    refusal = (
        "MadGraph ran with other values than the parameters of generate-madgraph:\n"
        f"  {difference}\n"
        "MadGraph ignores a setting that it does not know"
    )
    with pytest.raises(ProgramError, match=f"^{re.escape(refusal)}"):
        generation.run()
    record = generation.record
    assert record is not None and record.latest_run.status == "failed"
    monkeypatch.delenv("FAKE_MG5_IGNORED")
    assert generation.run().is_done


def test_a_generation_of_too_many_events_is_refused_before_it_starts(
    production: MCProduction, mg5_path: Path
) -> None:
    generation = MadGraphGeneration(
        production.job("HToBB", 1),
        n_events=1_000_001,
        program_paths={"madgraph": mg5_path},
    )
    with pytest.raises(ValueError, match="^n_events must be at most 1000000"):
        generation.run()
    assert generation.record is None


def test_a_model_copy_cut_short_is_sealed_and_replaced(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def copy_cut_short(source: Path, destination: Path, **_: object) -> None:
        destination.mkdir(parents=True)
        (destination / "__init__.py").write_text("")
        raise OSError("copy cut short")

    task = MadGraphGeneration(
        production.job("HToWW4Q", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    with monkeypatch.context() as cut_short:
        cut_short.setattr(shutil, "copytree", copy_cut_short)
        with pytest.raises(OSError, match="cut short"):
            task.run()
    stamp = read_stamp(task.task_dir)
    assert stamp is not None and "models" in stamp.artifacts
    record = task.run()
    assert record.is_done and record.latest_run.set_aside is None
    assert (task.task_dir / "models" / "heft" / "py3_model.pkl").is_file()


def test_a_process_directory_without_its_process_card_is_unconfirmed(
    production: MCProduction, mg5_path: Path
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    assert task.unconfirmed_artifacts == ()
    cards_dir = task.task_dir / "process" / "Cards"
    cards_dir.mkdir(parents=True)
    assert task.unconfirmed_artifacts == ("process",)
    (cards_dir / "proc_card_mg5.dat").write_text("generate p p > h\n")
    assert task.unconfirmed_artifacts == ()


@pytest.mark.parametrize(
    ("renamed", "run_name"),
    [("HToBB", "run_01"), ("TTBar", "run_01_decayed_1")],
    ids=["without MadSpin", "with MadSpin"],
)
def test_a_process_named_as_the_folder_of_the_logs_keeps_its_files_apart(
    tmp_path: Path, mg5_path: Path, renamed: str, run_name: str
) -> None:
    catalogue = edited_catalogue(tmp_path / "config", f"  {renamed}:\n", "  logs:\n")
    production = MCProduction.init("names", catalogue, project_dir=tmp_path / "names")
    production.specify_jobs("logs", [1])
    task = MadGraphGeneration(
        production.job("logs", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    assert task.artifacts[:3] == ("process", "process.mg5", "launch.mg5")
    record = task.run()
    process_dir = task.task_dir / "process"
    process_script = (task.task_dir / "process.mg5").read_text().splitlines()
    launch_script = (task.task_dir / "launch.mg5").read_text().splitlines()
    assert process_script[-1] == f"output {process_dir.resolve()}"
    assert launch_script[0] == f"launch {process_dir.resolve()}"
    assert record.outputs[EVENTS_OUTPUT].path == (
        process_dir / "Events" / run_name / "unweighted_events.lhe.gz"
    )
    assert {
        output.path.parent
        for name, output in record.outputs.items()
        if name != EVENTS_OUTPUT
    } == {process_dir / "Cards"}
    assert [path.name for path in (task.task_dir / LOGS_DIR).iterdir()] == [
        f"{record.latest_run.run_id}.log"
    ]


@pytest.mark.parametrize(
    ("settings", "error"),
    [
        ({"n_events": 0}, "n_events must be positive, got 0"),
        ({"n_events": 10, "n_cores": 0}, "n_cores must be positive, got 0"),
    ],
)
def test_generate_refuses_invalid_settings_before_anything_is_recorded(
    production: MCProduction,
    mg5_path: Path,
    settings: dict[str, Any],
    error: str,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    task = MadGraphGeneration(
        production.job("HToBB", 1), program_paths={"madgraph": mg5_path}, **settings
    )
    with pytest.raises(ValueError, match=error):
        task.run()
    assert_task_left_out(task.job, task.name, task.task_dir)


def test_generate_refuses_a_directory_whose_path_holds_whitespace(
    tmp_path: Path, omphjc_home: Path, mg5_path: Path
) -> None:
    production = MCProduction.init(
        "test", catalogue_path(), project_dir=tmp_path / "my runs"
    )
    production.specify_jobs("HToBB", [1])
    task = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    with pytest.raises(ValueError, match="cannot run in a path with whitespace"):
        task.run()
    assert task.record is None


def test_generate_refuses_a_model_copy_that_overlaps_the_model_folder(
    tmp_path: Path, mg5_path: Path
) -> None:
    project_dir = tmp_path.resolve() / "project"
    task_dir = project_dir / "HToWW4Q" / "job_1" / "generate-madgraph"
    model_dir = task_dir / "models" / "heft"
    catalogue = edited_catalogue(
        tmp_path / "config",
        "    models_dir: models\n",
        f"    models_dir: {model_dir.parent}\n",
    )
    production = MCProduction.init("overlap", catalogue, project_dir=project_dir)
    production.specify_jobs("HToWW4Q", [1])
    shutil.copytree(config_dir() / "models" / "heft", model_dir)
    task = MadGraphGeneration(
        production.job("HToWW4Q", 1), n_events=10, program_paths={"madgraph": mg5_path}
    )
    with pytest.raises(ValueError, match="model input.*overlaps"):
        task.run()
    assert task.record is None
    assert UFOModel.read(model_dir) == UFOModel.read(config_dir() / "models" / "heft")


@pytest.mark.parametrize("name", [MODEL_INPUT, MADSPIN_CARD_INPUT])
def test_a_forced_rerun_preserves_an_input_inside_an_old_artifact(
    production: MCProduction, mg5_path: Path, name: str
) -> None:
    job = production.job("HToWW4Q" if name == MODEL_INPUT else "TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    record = task.run()
    events = record.outputs[EVENTS_OUTPUT].path
    before = task.record_path.read_bytes(), events.read_bytes()
    if name == MODEL_INPUT:
        source = task.task_dir / "models" / "heft"
        process = replace(task.process, model="sm")
    else:
        source = task.task_dir / "process" / "Cards" / MadSpinCard.file_name
        process = task.process
    rerun = replace(task, input_paths={name: source}, process=process)
    with pytest.raises(ValueError, match=f"{name} input.*overlaps"):
        rerun.run(force=True)
    assert source.exists()
    assert (task.record_path.read_bytes(), events.read_bytes()) == before


def _assert_rerun_preserves_card(task: MadGraphGeneration, card: Path) -> None:
    events = task.outputs[EVENTS_OUTPUT].path
    files = (task.record_path, events, card)
    before = [path.read_bytes() for path in files]
    with pytest.raises(ValueError, match="madspin_card input.*overlaps"):
        replace(task, input_paths={MADSPIN_CARD_INPUT: card}).run(force=True)
    assert [path.read_bytes() for path in files] == before


@pytest.mark.parametrize("destination", ["inside", "outside"])
def test_a_rerun_cannot_clear_a_card_reached_through_a_link_and_parent(
    production: MCProduction, mg5_path: Path, tmp_path: Path, destination: str
) -> None:
    job = production.job("TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    process = task.task_dir / "process"
    link = tmp_path / "previous"
    link.symlink_to(process / "Events", target_is_directory=True)
    card = process / "Cards" / MadSpinCard.file_name
    if destination == "inside":
        source = link / ".." / "Cards" / card.name
    else:
        # Even a card outside process/ needs Events/ for the two parent steps.
        card = shutil.copyfile(card, task.task_dir / "outside.dat")
        source = link / ".." / ".." / card.name
    assert source.samefile(card)
    _assert_rerun_preserves_card(task, source)


@pytest.mark.parametrize("link_to", ["file", "directory"])
def test_a_rerun_preserves_a_directory_link_on_the_way_to_a_card(
    production: MCProduction, mg5_path: Path, tmp_path: Path, link_to: str
) -> None:
    job = production.job("TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    card = job.spec.resolved_path("madgraph.madspin_card")
    inner = task.task_dir / "process" / "source"
    inner.symlink_to(card.parent, target_is_directory=True)
    outer = tmp_path / "previous"
    if link_to == "file":
        outer.symlink_to(inner / card.name)
        source = outer
    else:
        outer.symlink_to(inner, target_is_directory=True)
        source = outer / card.name
    assert source.samefile(card)
    _assert_rerun_preserves_card(task, source)


def test_a_rerun_preserves_a_card_reached_through_the_macos_data_volume(
    production: MCProduction, mg5_path: Path
) -> None:
    directory = production.project_dir
    alias = Path("/System/Volumes/Data") / directory.relative_to(directory.anchor)
    if not alias.exists() or not alias.samefile(directory):
        pytest.skip("The project has no alias on the macOS Data volume")
    job = production.job("TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    card = task.task_dir / "process" / "Cards" / MadSpinCard.file_name
    source = alias / card.relative_to(directory)
    assert source.samefile(card)
    _assert_rerun_preserves_card(task, source)


@pytest.mark.parametrize("kind", ["log", "heartbeat", "placed", "record", "stamp"])
def test_a_rerun_preserves_a_card_at_a_path_it_would_remove(
    production: MCProduction, mg5_path: Path, kind: str
) -> None:
    job = production.job("TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    record = task.run()
    run_id = record.latest_run.run_id
    card = {
        "log": task.log_path(run_id),
        "heartbeat": task.heartbeat_path(run_id),
        "placed": task.task_dir / task.placed_inputs_dir / "card.dat",
        "record": task.record_path,
        "stamp": task.task_dir / STAMP_FILE,
    }[kind]
    if kind in {"log", "heartbeat", "placed"}:
        card.parent.mkdir(exist_ok=True)
        shutil.copyfile(job.spec.resolved_path("madgraph.madspin_card"), card)
    _assert_rerun_preserves_card(task, card)


def test_a_rerun_recognizes_the_same_project_under_two_unicode_spellings(
    tmp_path: Path, mg5_path: Path
) -> None:
    directory = tmp_path / "caf\u00e9"
    alias = tmp_path / "cafe\u0301"
    production = MCProduction.init("test", catalogue_path(), project_dir=directory)
    if not alias.exists() or not alias.samefile(directory):
        pytest.skip("The filesystem distinguishes the two spellings")
    production.specify_jobs("TTBar", [1])
    job = production.job("TTBar", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    task.run()
    card = task.task_dir / "process" / "Cards" / MadSpinCard.file_name
    source = alias / card.relative_to(production.project_dir)
    assert source.samefile(card)
    _assert_rerun_preserves_card(task, source)


@pytest.mark.parametrize("sample", ["HToBB", "TTBar"])
def test_disabled_madspin_refuses_an_explicit_card_before_preparation(
    production: MCProduction, sample: str
) -> None:
    job = production.job(sample, 1)
    with pytest.raises(ValueError, match="MadSpin disabled.*uses_madspin=True"):
        MadGraphGeneration(
            job,
            n_events=10,
            uses_madspin=False,
            input_paths={MADSPIN_CARD_INPUT: Path("absent.dat")},
        )


def test_model_search_location_and_selected_model_are_distinct(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    model = tmp_path / "other models" / "heft"
    model.mkdir(parents=True)
    task = MadGraphGeneration(
        job, n_events=10, input_defaults={"models_dir": model.parent}
    )
    assert task.input_path(MODEL_INPUT) == model
    supplied = tmp_path / "custom"
    assert (
        replace(task, input_paths={MODEL_INPUT: supplied}).input_path(MODEL_INPUT)
        == supplied
    )
    with pytest.raises(ValueError, match="input_defaults.*'model'"):
        replace(task, input_defaults={"model": model})


@pytest.mark.parametrize("path", ["", "../other", "config/../../models"])
def test_recorded_default_locations_stay_in_the_project(
    production: MCProduction, mg5_path: Path, path: str
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path})
    record = task.run()
    changed = replace(
        record,
        run_options={**record.run_options, "input_defaults": {"models_dir": path}},
    )
    with pytest.raises(ValueError, match=r"input_defaults\.models_dir"):
        job.get_task(changed)


def test_a_changed_madspin_card_refuses_a_done_generation_unless_accepted(
    production: MCProduction, mg5_path: Path, tmp_path: Path
) -> None:
    job = production.job("TTBar", 1)
    done = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    card_text = job.spec.resolved_path("madgraph.madspin_card").read_text()
    card_path = tmp_path / "madspin_card.dat"
    card_path.write_text(card_text + "# a comment\n")

    def generation() -> MadGraphGeneration:
        return MadGraphGeneration(
            job,
            n_events=10,
            input_paths={MADSPIN_CARD_INPUT: card_path},
            program_paths={"madgraph": mg5_path},
        )

    assert generation().run() == done
    card_path.write_text(
        card_text.replace("max_weight_ps_point 400", "max_weight_ps_point 100")
    )
    with pytest.raises(ValueError, match="fingerprint of madspin_card") as refusal:
        generation().run()
    assert "with --accept-input" in str(refusal.value)
    accepted = generation().run(accept_input=True)
    assert accepted.runs == done.runs
    acceptance = accepted.accepted[MADSPIN_CARD_INPUT]
    assert acceptance.fingerprint == MadSpinCard.read(card_path).fingerprint()


def test_a_changed_model_refuses_a_done_generation_unless_forced(
    production: MCProduction, mg5_path: Path, tmp_path: Path
) -> None:
    job = production.job("HToWW4Q", 1)
    done = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    model_dir = tmp_path / "heft"
    shutil.copytree(
        model_directory(job.spec.madgraph, base_dir=job.spec.base_dir), model_dir
    )
    (model_dir / "py3_model.pkl").write_bytes(b"cache")
    (model_dir / ".DS_Store").write_bytes(b"folder view")

    def generation() -> MadGraphGeneration:
        return MadGraphGeneration(
            job,
            n_events=10,
            input_paths={MODEL_INPUT: model_dir},
            program_paths={"madgraph": mg5_path},
        )

    assert generation().run() == done
    (model_dir / "restrict_edited.dat").write_text("edited\n")
    with pytest.raises(ValueError, match="fingerprint of model"):
        generation().run()
    task = generation()
    replaced = task.run(force=True)
    assert replaced.input_fingerprints == {
        MODEL_INPUT: UFOModel.read(model_dir).fingerprint()
    }
    copy_dir = task.task_dir / "models" / "heft"
    assert UFOModel.read(copy_dir) == UFOModel.read(model_dir)
    assert not (copy_dir / ".DS_Store").exists()


def test_a_generation_can_look_for_models_in_the_project_root(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    config = replace(job.spec.madgraph, models_dir=str(job.project_dir))
    job.spec = replace(job.spec, madgraph=config)
    model = job.project_dir / "heft"
    model.mkdir()

    task = MadGraphGeneration(job, n_events=10)
    assert task.input_defaults["models_dir"] == job.project_dir
    assert task.input_path(MODEL_INPUT) == model


def test_a_given_model_is_read_without_a_look_at_the_model_of_the_catalogue(
    tmp_path: Path, mg5_path: Path
) -> None:
    catalogue = export_config(tmp_path / "config") / "jetclass.yaml"
    unused_path = catalogue.parent / "models" / "sm"
    unused_path.write_text("not a model")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    production.specify_jobs("TTBar", [1])
    job = production.job("TTBar", 1)
    model_dir = job.spec.base_dir / "models" / "heft"
    given = MadGraphGeneration(
        job,
        n_events=10,
        input_paths={MODEL_INPUT: model_dir},
        program_paths={"madgraph": mg5_path},
    )
    given.prepare()
    assert given.inputs[MODEL_INPUT].path == model_dir
    message = (
        "`processes.TTBar.madgraph.models_dir`: "
        f"{job.spec.base_dir / 'models' / 'sm'} "
        "is not a directory.\nRestore the model directory or supply a "
        "different model location."
    )
    with pytest.raises(UnreadableFileError, match=f"^{re.escape(message)}$"):
        MadGraphGeneration(
            job, n_events=10, program_paths={"madgraph": mg5_path}
        ).prepare()


def test_a_given_madspin_card_is_read_after_the_card_of_the_catalogue_is_removed(
    tmp_path: Path, mg5_path: Path
) -> None:
    default_path = tmp_path / "default.dat"
    given_path = tmp_path / "given.dat"
    for card_path in (default_path, given_path):
        shutil.copyfile(config_dir() / "madspin" / "TTBar.dat", card_path)
    catalogue = edited_catalogue(
        tmp_path / "config",
        "madspin_card: madspin/TTBar.dat",
        f"madspin_card: {default_path}",
    )
    models_dir = catalogue.parent / "models"
    shutil.copytree(models_dir / "heft", models_dir / "sm")
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    production.specify_jobs("TTBar", [1])

    def generation(**input_paths: Path) -> MadGraphGeneration:
        return MadGraphGeneration(
            production.job("TTBar", 1),
            n_events=10,
            input_paths=input_paths,
            program_paths={"madgraph": mg5_path},
        )

    done = generation(madspin_card=given_path).run()
    default_path.unlink()
    given = generation(madspin_card=given_path)
    given.prepare()
    assert given.inputs[MADSPIN_CARD_INPUT].path == given_path
    assert given.run() == done
    # The model is still compared, though the card of the catalogue is gone.
    recorded = done.inputs[MODEL_INPUT]
    current = given.requires[MODEL_INPUT].current_fingerprint(
        MODEL_INPUT, given, recorded, given.job.records()
    )
    assert current is not None and current.fingerprint == recorded.fingerprint
    with pytest.raises(
        MissingFileError, match="^`processes.TTBar.madgraph.madspin_card`: "
    ):
        generation().prepare()


def test_a_detector_card_that_is_a_directory_is_refused_and_not_taken_as_removed(
    tmp_path: Path,
) -> None:
    card_path = tmp_path / "card.tcl"
    shutil.copyfile(config_dir() / "delphes" / "delphes_card_JetClass.tcl", card_path)
    catalogue = edited_catalogue(
        tmp_path / "config",
        "detector_card: delphes/delphes_card_JetClass.tcl",
        f"detector_card: {card_path}",
    )
    production = MCProduction.init("dev", catalogue, project_dir=tmp_path / "dev")
    production.specify_jobs("HToBB", [1])
    job = production.job("HToBB", 1)
    recorded = TaskFile(task=None, path=card_path)
    card_path.unlink()

    def current(simulation: DelphesSimulation) -> object:
        declaration = simulation.requires[DETECTOR_CARD_INPUT]
        return declaration.current_fingerprint(
            DETECTOR_CARD_INPUT, simulation, recorded, simulation.job.records()
        )

    for simulation, subject in (
        (DelphesSimulation(job), "`processes.HToBB.delphes.detector_card`"),
        (
            DelphesSimulation(job, input_paths={DETECTOR_CARD_INPUT: card_path}),
            None,
        ),
    ):
        assert current(simulation) is None
        card_path.mkdir()
        with pytest.raises(UnreadableFileError) as refusal:
            current(simulation)
        card_path.rmdir()
        assert (refusal.value.subject, refusal.value.problem) == (
            subject,
            "is a directory",
        )


@pytest.mark.integration
@pytest.mark.skipif(
    shutil.which("mg5_aMC") is None, reason="MadGraph's mg5_aMC is not on PATH"
)
def test_madgraph_generates_a_small_sample(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    record = MadGraphGeneration(job, n_events=20).run()
    assert record.metadata["n_events"] == 20
    assert record.metadata["max_n_matched_jets"] == 0
    assert Banner.read(record.outputs[EVENTS_OUTPUT].path).seed == job.seed


def test_shower_needs_a_finished_madgraph_stage(
    production: MCProduction,
    delphes_pythia8_path: Path,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(ValueError, match="Run a generate task first"):
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    assert_task_left_out(job, "shower-pythia", job.job_dir.parent)


def test_a_shower_writes_its_command_file_from_its_settings(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    job = production.job("HToBB", 1)
    shower = PythiaShower(
        job,
        settings={"PartonLevel:MPI": False, "Check:epTolErr": 0.02},
        program_paths={"pythia": delphes_pythia8_path},
    )
    record = shower.run()
    settings = PythiaCmnd.read(shower.outputs[PythiaCmnd.card_name].path).settings
    assert settings["PartonLevel:MPI"] == "off"
    assert settings["Check:epTolErr"] == "0.02"
    assert "Tune:pp" not in settings
    assert settings["Beams:frameType"] == "4"
    assert record.parameters == _shower_parameters(
        job, {"PartonLevel:MPI": False, "Check:epTolErr": 0.02}
    )
    reopened = PythiaShower.from_record(job, record)
    assert reopened.settings == shower.settings
    assert replace(shower, settings=dict(shower.settings)).run() == record


@pytest.mark.parametrize(
    "settings", [{"Tune:pp": 5}, Replace({"JetMatching:merge": True})]
)
def test_shower_matches_its_preview_for_the_same_generation(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, Any],
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    preview = PythiaShower.preview(
        job.spec,
        lhe_path=Path("events.lhe"),
        n_events=10,
        seed=job.seed,
        settings=settings,
    )
    monkeypatch.setenv("FAKE_MG5_BANNER_EVENTS", "10")
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(
        job, settings=settings, program_paths={"pythia": delphes_pythia8_path}
    )
    shower.run()
    written = shower.outputs[PythiaCmnd.card_name].path.read_text(encoding="utf-8")
    assert written == preview.to_text(title=job.identity.process)


def test_shower_records_what_it_made_and_keeps_it(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    generated = MadGraphGeneration(
        production.job("HToBB", 1), n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    job = production.job("HToBB", 1)
    record = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    assert PythiaShower(job).record == record
    assert record.is_done
    assert record.parameters == _shower_parameters(job)
    assert record.inputs == {EVENTS_INPUT: generated.result.outputs[EVENTS_OUTPUT]}
    metadata = record.result.metadata
    assert metadata["n_events"] == 1
    assert metadata["pythia_version"] == "8.318"
    assert metadata["events_read"] == 1
    assert "matching_efficiency" not in metadata
    card_outputs = {
        name: output for name, output in record.outputs.items() if name != EVENTS_OUTPUT
    }
    assert card_outputs == {
        "command_file": _fingerprinted(
            "shower-pythia",
            "command_file",
            job.job_dir / "shower-pythia" / "pythia.cmnd",
            PythiaCmnd,
        ),
        "particles_card": _fingerprinted(
            "shower-pythia",
            "particles_card",
            job.job_dir / "shower-pythia" / "particles_card.tcl",
            ParticlesCard,
        ),
    }
    assert "settings" not in metadata
    root_path = job.job_dir / "shower-pythia" / "particles.root"
    assert root_path.is_file()
    assert record.result.outputs[EVENTS_OUTPUT] == _fingerprinted(
        "shower-pythia", EVENTS_OUTPUT, root_path, DelphesROOTFile
    )
    shower_dir = job.job_dir / "shower-pythia"
    cmnd = (shower_dir / "pythia.cmnd").read_text()
    assert "Beams:LHEF = events.lhe" in cmnd
    assert "Random:seed = 10000001" in cmnd and "Main:numberOfEvents = 10000" in cmnd
    assert (shower_dir / "particles_card.tcl").read_text() == particles_card_text()
    assert not (shower_dir / "events.lhe").exists()
    log = PythiaShower(job).log_path(record.latest_run.run_id).read_text()
    assert [line for line in log.splitlines() if line.startswith("$ ")] == [
        f"$ {delphes_pythia8_path} particles_card.tcl pythia.cmnd particles.root"
    ]
    stamp = read_stamp(shower_dir)
    assert stamp is not None and stamp.owner == "shower-pythia"
    assert stamp.details == {"process": "HToBB"}
    assert set(stamp.artifacts) == {
        "pythia.cmnd",
        "particles_card.tcl",
        "particles.root",
    }

    kept = PythiaShower(
        production.job("HToBB", 1), program_paths={"pythia": delphes_pythia8_path}
    ).run()
    assert kept == record
    changes = {"Main:timesAllowErrors": 5}
    added = re.escape("unexpected settings.Main:timesAllowErrors: 5")
    with pytest.raises(ValueError, match=added):
        PythiaShower(
            production.job("HToBB", 1),
            settings=changes,
            program_paths={"pythia": delphes_pythia8_path},
        ).run()
    forced = PythiaShower(
        production.job("HToBB", 1),
        settings=changes,
        program_paths={"pythia": delphes_pythia8_path},
    ).run(force=True)
    assert forced.parameters == _shower_parameters(job, changes)
    assert (
        "Main:timesAllowErrors = 5"
        in (job.job_dir / "shower-pythia" / "pythia.cmnd").read_text()
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"JetMatching:merge ": False},
        {" JetMatching:merge": False},
        {"JetMatching:merge=off": True},
        {"Tune:pp": "14\nJetMatching:merge = off"},
        {"Tune:pp": "14\rJetMatching:merge = off"},
        {"Tune:pp": "14\u2028JetMatching:merge = off"},
    ],
)
def test_a_shower_refuses_settings_that_would_change_the_veto_in_the_file(
    production: MCProduction, settings: dict[str, object]
) -> None:
    with pytest.raises(ValueError, match=r"^`settings`.*(name|one line)"):
        PythiaShower(production.job("ZJetsToNuNu", 2), settings=settings)


@pytest.mark.parametrize(
    "name", ["BEAMS:lhef", "main:numberofevents", "Random:setSeed", "Random:seed"]
)
def test_shower_settings_cannot_change_the_run(
    production: MCProduction, name: str
) -> None:
    with pytest.raises(ValueError, match=rf"^`settings`.*cannot set '{name}'"):
        PythiaShower(production.job("HToBB", 1), settings={name: 1})


@pytest.mark.parametrize("make", [dict, Replace], ids=["update", "replacement"])
def test_a_shower_refuses_to_take_the_matching_settings_from_the_event_file(
    production: MCProduction, make: Callable[[dict[str, object]], Mapping[str, object]]
) -> None:
    with pytest.raises(
        ValueError, match=r"^`settings` cannot turn 'JetMatching:setMad' on\."
    ):
        PythiaShower(
            production.job("ZJetsToNuNu", 1),
            settings=make({"JetMatching:setMad": True}),
        )


def test_a_shower_inherits_the_veto_unless_a_setting_changes_it(
    production: MCProduction,
    mg5_path: Path,
) -> None:
    job = production.job("ZJetsToNuNu", 2)
    shower = PythiaShower(job, settings={"Tune:pp": 14})
    given = {**job.spec.pythia.settings, "Tune:pp": 14}
    assert shower.settings == given
    assert shower.settings.derived == {}
    with pytest.raises(RuntimeError, match="prepare"):
        _ = shower.parameters
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower.prepare()
    assert shower.settings["JetMatching:merge"] is True
    assert shower.settings["JetMatching:qCut"] == 45
    assert shower.settings.derived.keys() == shower.settings.keys() - given.keys()
    assert shower.parameters == {"settings": shower.settings}

    spelled = PythiaShower(job, settings={"jetmatching:MERGE": "yes"})
    spelled.prepare()
    assert spelled.settings["jetmatching:MERGE"] == "yes"
    assert "JetMatching:merge" not in spelled.settings
    assert spelled.settings["JetMatching:scheme"] == 1


def test_a_copied_shower_keeps_its_given_settings_and_derives_the_others_again(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(job)
    defaults = job.spec.pythia
    updated = replace(
        defaults,
        settings={**defaults.settings, "Tune:pp": 9},
        matching_defaults={**defaults.matching_defaults, "JetMatching:scheme": 4},
    )
    job.spec = replace(job.spec, pythia=updated)
    copy = replace(shower, tag="copy")
    copy.prepare()
    assert "Tune:pp" not in copy.settings
    assert copy.settings["JetMatching:scheme"] == 4

    changed = replace(shower, settings={"Check:epTolErr": 0.02})
    changed.prepare()
    assert changed.settings["Tune:pp"] == 9
    assert changed.settings["JetMatching:scheme"] == 4


def test_a_change_of_a_prepared_shower_keeps_what_follows_the_generation(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    shower = PythiaShower(job)
    shower.prepare()
    derived = shower.settings.derived
    copy = replace(shower, tag="copy")
    tuned = replace(shower, settings=shower.settings | {"Tune:pp": 5})
    fixed = replace(shower, settings=shower.settings | {"JetMatching:qCut": 50})
    frozen = replace(shower, settings={**shower.settings, "Tune:pp": 5})
    assert copy.settings.derived == tuned.settings.derived == derived
    assert fixed.settings.derived.keys() == derived.keys() - {"JetMatching:qCut"}
    both = shower.settings | {"jetmatching:qcut": 50}
    assert (both["JetMatching:qCut"], both["jetmatching:qcut"]) == (45, 50)
    with pytest.raises(ValueError, match="must use one spelling for each name"):
        replace(shower, settings=both)
    assert frozen.settings.derived == {}

    replace(generation, run_card={"xqcut": 60}).run(force=True)
    for task, q_cut in ((copy, 90), (tuned, 90), (fixed, 50), (frozen, 45)):
        task.prepare()
        assert task.settings["JetMatching:qCut"] == q_cut
    assert tuned.settings["Tune:pp"] == 5


def test_shower_uses_the_generation_that_supplied_its_events(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    ordinary = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    ordinary.run()
    tagged = replace(
        ordinary,
        tag="tuned",
        run_card={"xqcut": 50, "maxjetflavor": 4},
        process=replace(ordinary.process, generate=("p p > z j",)),
    )
    monkeypatch.setenv("FAKE_MG5_MATCHED_JETS", "1")
    tagged.run()
    shower = PythiaShower(
        job, upstream=[tagged.name], program_paths={"pythia": delphes_pythia8_path}
    )
    restored = []
    get_task = Job.get_task

    def counted(self: Job, key: str | TaskRecord) -> Task:
        restored.append(key)
        return get_task(self, key)

    with monkeypatch.context() as patch:
        patch.setattr(Job, "get_task", counted)
        shower.prepare()
        source = shower.input_sources[EVENTS_INPUT]
        assert isinstance(source.task, MadGraphGeneration)
        assert source.task.run_card["xqcut"] == 50
        assert source.record.metadata["max_n_matched_jets"] == 1
        assert len(restored) == 1
        assert restored[0].identity == tagged.identity

    selected = shower.settings
    assert selected["JetMatching:qCut"] == 75
    assert selected["JetMatching:nQmatch"] == 4
    assert selected["JetMatching:nJetMax"] == 1
    record = shower.run()
    assert record.parameters["settings"] == selected
    reopened = job.get_task(shower.name)
    reopened.prepare()
    assert reopened.parameters == record.parameters
    card = PythiaCmnd.read(shower.outputs[PythiaCmnd.card_name].path)
    assert card.settings["JetMatching:qCut"] == "75"
    override = replace(shower, settings={"jetmatching:qcut": 60})
    override.prepare()
    assert override.settings["jetmatching:qcut"] == 60
    assert "JetMatching:qCut" not in override.settings

    replace(tagged, run_card={"xqcut": 60, "maxjetflavor": 4}).run(force=True)
    with pytest.raises(
        ValueError, match=r"`?settings\.JetMatching:qCut: expected 75.0, got 90.0"
    ):
        shower.run()


@pytest.mark.parametrize("expression", ["p p > z j # one j", "p p > z j$j"])
def test_reopened_showers_recompute_only_derived_matching_settings(
    expression: str,
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    fixed = replace(
        shower,
        tag="fixed",
        settings={
            "JetMatching:qCut": 45,
            "JetMatching:nQmatch": 5,
            "JetMatching:nJetMax": 2,
        },
    )
    following = shower.run()
    explicit = fixed.run()
    assert following.parameters == explicit.parameters
    values = {f"JetMatching:{key}" for key in ("qCut", "nQmatch", "nJetMax")}
    assert values <= following.derived_parameters["settings"].keys()
    assert values <= explicit.given_parameters["settings"].keys()

    # The two showers saw identical events and settings. Only one follows
    # the generator when its cuts and process change.
    monkeypatch.setenv("FAKE_MG5_MATCHED_JETS", "1")
    replace(
        generation,
        run_card={"xqcut": 60, "maxjetflavor": 4},
        process=replace(generation.process, generate=(expression,)),
    ).run(force=True)
    with pytest.raises(ValueError, match="fingerprint of events: expected"):
        job.get_task(fixed.name).run()
    reopened = replace(job.get_task(shower.name), program_paths=shower.program_paths)
    with pytest.raises(ValueError, match=r"settings\.JetMatching"):
        reopened.run()
    record = reopened.run(force=True)
    settings = record.parameters["settings"]
    card = PythiaCmnd.read(reopened.outputs[PythiaCmnd.card_name].path)
    for key, value in [("qCut", 90), ("nQmatch", 4), ("nJetMax", 1)]:
        assert settings[f"JetMatching:{key}"] == value
        assert card.settings[f"JetMatching:{key}"] == str(value)


@pytest.mark.parametrize("jets", ["j j", "2j", "J J"])
def test_shower_uses_the_recorded_jet_count_after_the_export_is_gone(
    jets: str,
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    process = replace(
        job.spec.madgraph.process,
        generate=("p p > ve ve~ j @0", f"p p > ve ve~ {jets} @1"),
    )
    generation = MadGraphGeneration(
        job, n_events=10, process=process, program_paths={"madgraph": mg5_path}
    )
    assert generation.run().metadata["max_n_matched_jets"] == 2
    (generation.task_dir / "process/SubProcesses/proc_characteristics").unlink()

    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    record = shower.run()
    key = "JetMatching:nJetMax"
    assert record.parameters["settings"][key] == 2
    assert (
        PythiaCmnd.read(shower.outputs[PythiaCmnd.card_name].path).settings[key] == "2"
    )
    reopened = job.get_task(record)
    reopened.prepare()
    assert reopened.settings[key] == 2


def test_only_a_derived_jet_limit_follows_the_reported_count(
    production: MCProduction,
    mg5_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    following = PythiaShower(job)
    explicit = PythiaShower(job, settings={"jetmatching:njetmax": 4})
    following.prepare()
    assert following.settings["JetMatching:nJetMax"] == 2

    # The process text stays the same. Only MadGraph's reported count changes.
    monkeypatch.setenv("FAKE_MG5_MATCHED_JETS", "0")
    generation.run(force=True)
    following.prepare()
    assert following.settings["JetMatching:nJetMax"] == 0
    explicit.prepare()
    assert explicit.settings["jetmatching:njetmax"] == 4


@pytest.mark.parametrize("count", [None, -1, True, 1.5, "2"])
def test_a_shower_cannot_guess_a_missing_or_invalid_recorded_count(
    production: MCProduction, mg5_path: Path, count: object
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    saved = json.loads(generation.record_path.read_text())
    metadata = saved["result"]["metadata"]
    if count is None:
        del metadata["max_n_matched_jets"]
    else:
        metadata["max_n_matched_jets"] = count
    generation.record_path.write_text(json.dumps(saved))

    with pytest.raises(ValueError, match="JetMatching:nJetMax"):
        PythiaShower(job).prepare()
    explicit = PythiaShower(job, settings={"JetMatching:nJetMax": 3})
    explicit.prepare()
    assert explicit.settings["JetMatching:nJetMax"] == 3


def test_a_shower_record_keeps_its_given_and_derived_settings_apart(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(
        job,
        settings={"jetmatching:QCUT": 50},
        program_paths={"pythia": delphes_pythia8_path},
    )
    record = shower.run()
    written = json.loads(shower.record_path.read_text())["parameters"]
    given, derived = written["given"]["settings"], written["derived"]["settings"]
    assert given == {**job.spec.pythia.settings, "jetmatching:QCUT": 50}
    assert derived == shower.settings.derived
    assert derived["JetMatching:nJetMax"] == 2
    assert {**derived, **given} == record.parameters["settings"]
    reopened = job.get_task(record)
    assert reopened.settings == shower.settings
    assert reopened.settings.derived == shower.settings.derived

    for changes, refusal in [
        ({"jetmatching:QCUT": 45}, "repeats entries of .*: 'jetmatching:QCUT'$"),
        ({"JetMatching:qCut": 45}, "`parameters.derived.settings` must use one spel"),
        ({"Random:seed": 5}, "`parameters.derived.settings` cannot set 'Random:seed'"),
        ({"Tune:pp": [5]}, "`parameters.derived.settings.*Tune:pp"),
    ]:
        invalid = {"settings": {**derived, **changes}}
        with pytest.raises(ValueError, match=refusal):
            job.get_task(replace(record, derived_parameters=invalid))
    with pytest.raises(ValueError, match="`parameters.derived.cuts` completes no map"):
        replace(record, derived_parameters={"cuts": {"pt": 5}})


def test_giving_a_derived_value_keeps_the_result_and_the_record(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    record = shower.run()
    given = replace(shower, settings={"JetMatching:qCut": 45})
    assert given.run() == record
    assert "JetMatching:qCut" in job.get_task(shower.name).settings.derived
    forced = given.run(force=True)
    assert forced.parameters == record.parameters
    assert "JetMatching:qCut" not in job.get_task(shower.name).settings.derived


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"JetMatching:merge": True}, "JetMatching:merge"),
        ({"JetMatching:coneRadius": 0.8}, "JetMatching:coneRadius"),
    ],
    ids=["merge", "cone"],
)
def test_restored_shower_refuses_matching_when_its_generation_disables_it(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    given: dict[str, Any],
    named: str,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    shower = PythiaShower(
        job,
        settings=given,
        program_paths={"pythia": delphes_pythia8_path},
    )
    record = shower.run()
    restored = job.get_task(record)
    replace(generation, run_card={"ickkw": 0}).run(force=True)
    message = f"^`generate-madgraph.run_card` did not request .* cannot use {named}\\."
    with pytest.raises(ValueError, match=message):
        restored.run(force=True)
    assert shower.record == record


def test_retry_follows_the_generation_even_when_the_sample_defaults_to_no_matching(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    replace(generation, run_card={"ickkw": 1, "xqcut": 40}).run()
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    monkeypatch.setenv("FAKE_DP8_FAIL", "exit")
    with pytest.raises(ProgramError, match="DelphesPythia8 failed"):
        shower.run()
    failed = job.get_task_record(shower.name)
    assert failed.parameters["settings"]["JetMatching:qCut"] == 60
    assert failed.parameters["settings"]["JetMatching:merge"] is True

    monkeypatch.delenv("FAKE_DP8_FAIL")
    generation.run(force=True)
    retry = replace(job.get_task(shower.name), program_paths=shower.program_paths)
    assert retry.run().parameters["settings"] == job.spec.pythia.settings
    card = PythiaCmnd.read(retry.outputs[PythiaCmnd.card_name].path)
    assert "JetMatching:merge" not in card.settings
    assert "JetMatching:qCut" not in card.settings


def test_shower_recomputes_matching_and_discards_it_after_failed_preparation(
    production: MCProduction,
    mg5_path: Path,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    shower = PythiaShower(job)
    shower.prepare()
    assert shower.settings["JetMatching:qCut"] == 45
    source = shower.input_sources[EVENTS_INPUT]
    assert isinstance(source.task, MadGraphGeneration)
    assert source.task.run_card["xqcut"] == 30
    replace(generation, run_card={"xqcut": 60}).run(force=True)
    assert shower.input_sources[EVENTS_INPUT] is source
    assert source.task.run_card["xqcut"] == 30
    assert source.record.parameters["run_card"]["xqcut"] == 30
    shower.prepare()
    current = shower.input_sources[EVENTS_INPUT]
    assert isinstance(current.task, MadGraphGeneration)
    assert current.task.run_card["xqcut"] == 60
    assert current.record.parameters["run_card"]["xqcut"] == 60
    assert shower.settings["JetMatching:qCut"] == 90
    replace(generation, run_card={"ickkw": 0}).run(force=True)
    shower.prepare()
    assert shower.settings == job.spec.pythia.settings
    assert shower.settings.derived == {}

    replace(generation, run_card={"xqcut": 60}).run(force=True)
    shower.prepare()
    replace(generation, run_card=Replace({"ickkw": 1})).run(force=True)
    with pytest.raises(ValueError, match="generate-madgraph.*xqcut"):
        shower.prepare()
    prepared_names = ("parameters", "inputs", "input_sources")
    for name in prepared_names:
        with pytest.raises(RuntimeError, match="prepare"):
            getattr(shower, name)
    assert shower.settings == job.spec.pythia.settings
    assert shower.settings.derived == {}

    generation.run(force=True)
    shower.prepare()
    assert shower.settings["JetMatching:qCut"] == 45
    generation.outputs[EVENTS_OUTPUT].path.unlink()
    with pytest.raises(ValueError, match="has not run to completion"):
        shower.prepare()
    for name in prepared_names:
        with pytest.raises(RuntimeError, match="prepare"):
            getattr(shower, name)
    assert shower.settings == job.spec.pythia.settings


def test_another_generator_does_not_inherit_catalogue_matching(
    production: MCProduction,
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    _record_generated_events(job, 10)
    shower = PythiaShower(job)
    shower.prepare()
    assert shower.settings == job.spec.pythia.settings


def test_a_nested_replacement_reaches_the_script_and_survives_reopening(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("HToBB", 1)
    task = MadGraphGeneration(
        job,
        n_events=10,
        run_card={"pt_min_pdg": Replace({6: 20})},
        program_paths={"madgraph": mg5_path},
    )
    record = task.run()
    commands = (task.task_dir / "launch.mg5").read_text().splitlines()
    assert "set pt_min_pdg {6: 20.0}" in commands
    assert "set ebeam1 6500.0" in commands
    assert record.parameters["run_card"]["pt_min_pdg"] == {"6": 20.0}
    assert job.get_task(task.name).parameters == task.parameters
    assert replace(task, tag="copy").parameters == task.parameters


def test_replacements_skip_catalogue_settings_and_keep_the_tool_rules(
    production: MCProduction,
    mg5_path: Path,
) -> None:
    job = production.job("ZJetsToNuNu", 2)
    task = MadGraphGeneration(job, n_events=10, run_card=Replace({"PTJ": 20}))
    assert task.run_card == {"ptj": 20}
    with pytest.raises(ValueError, match="is set by the seed of the job"):
        MadGraphGeneration(job, n_events=10, run_card=Replace({"iseed": 7}))
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    matching = PythiaShower(job, settings=Replace({}))
    matching.prepare()
    defaults = job.spec.pythia.matching_defaults
    values = {f"JetMatching:{key}" for key in ("qCut", "nJetMax", "nQmatch")}
    assert matching.settings.keys() == defaults.keys() | values
    assert matching.settings.derived == matching.settings
    with pytest.raises(ValueError, match="cannot set 'Random:seed'"):
        PythiaShower(job, settings=Replace({"Random:seed": 7}))
    shower = PythiaShower(job, settings=Replace({"JetMatching:merge": False}))
    assert shower.settings == {"JetMatching:merge": False}


def test_recorded_mappings_are_complete_even_when_empty(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("HToBB", 1)
    assert MadGraphGeneration(job, n_events=10, run_card={}).run_card
    assert PythiaShower(job, settings={}).settings
    generation = MadGraphGeneration(
        job, n_events=10, run_card=Replace({}), program_paths={"madgraph": mg5_path}
    )
    shower = PythiaShower(
        job, settings=Replace({}), program_paths={"pythia": delphes_pythia8_path}
    )
    for task, name in [(generation, "run_card"), (shower, "settings")]:
        record = task.run()
        assert record.parameters[name] == {}
        reopened = job.get_task(task.name)
        reopened.prepare()
        assert reopened.parameters[name] == {}
        copy = replace(reopened, tag="copy")
        copy.prepare()
        assert copy.parameters[name] == {}

    restored = replace(job.get_task(shower.name), program_paths=shower.program_paths)
    restored.run(force=True)
    card = PythiaCmnd.read(restored.outputs[PythiaCmnd.card_name].path)
    assert "Beams:frameType" not in card.settings
    assert card.settings["Beams:LHEF"] == "events.lhe"


def test_a_veto_warning_made_an_error_preserves_the_previous_shower(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    shower.run()
    events = shower.outputs[EVENTS_OUTPUT].path
    before = shower.record_path.read_bytes(), events.read_bytes()
    disabled = replace(shower, settings={"JetMatching:doVeto": False})
    missing = delphes_pythia8_path.with_name("missing")
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatchingWarning)
        with pytest.raises(SoftwareNotFoundError, match="missing"):
            replace(disabled, program_paths={"pythia": missing}).run(force=True)
        with pytest.raises(MatchingWarning):
            disabled.run(force=True)
    assert (shower.record_path.read_bytes(), events.read_bytes()) == before


def test_matching_turned_off_gives_no_warning_for_events_without_matching(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(
        job,
        settings={"JetMatching:merge": False},
        program_paths={"pythia": delphes_pythia8_path},
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatchingWarning)
        record = shower.run()
    assert record.parameters["settings"]["JetMatching:merge"] is False
    assert "matching_efficiency" not in record.metadata


def test_shower_records_the_matching_efficiency_of_a_matched_process(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_MG5_EVENTS", "4")
    MadGraphGeneration(
        production.job("ZJetsToNuNu", 2),
        n_events=10,
        program_paths={"madgraph": mg5_path},
    ).run()
    record = PythiaShower(
        production.job("ZJetsToNuNu", 2), program_paths={"pythia": delphes_pythia8_path}
    ).run()
    assert record.result.metadata["events_read"] == 4
    assert record.result.metadata["matching_efficiency"] == 0.5
    assert record.result.metadata["n_events"] == 2
    cmnd = (
        tmp_path / "ZJetsToNuNu" / "job_2" / "shower-pythia" / "pythia.cmnd"
    ).read_text()
    assert "JetMatching:merge = on" in cmnd


def test_a_matched_shower_without_the_jet_veto_warns_once(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 2)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    disabled = PythiaShower(
        job,
        settings={"JetMatching:doVeto": "off"},
        program_paths={"pythia": delphes_pythia8_path},
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", MatchingWarning)
        disabled.prepare()
        with pytest.warns(
            MatchingWarning, match="^shower-pythia turns Pythia's jet veto off"
        ) as seen:
            disabled_record = disabled.run()
        assert len(seen) == 1
        assert disabled.run() == disabled_record
        changed = replace(disabled, settings=disabled.settings | {"Tune:pp": 14})
        with pytest.raises(ValueError, match="Tune:pp"):
            changed.run()
    card = PythiaCmnd.read(disabled.outputs[PythiaCmnd.card_name].path)
    assert card.settings["JetMatching:doVeto"] == "off"
    assert card.settings["JetMatching:merge"] == "on"


def test_a_matched_shower_cannot_turn_the_matching_off(
    production: MCProduction, mg5_path: Path
) -> None:
    job = production.job("ZJetsToNuNu", 2)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    shower = PythiaShower(job, settings={"JetMatching:merge": False})
    with pytest.raises(ValueError, match="^`generate-madgraph.run_card` requested MLM"):
        shower.prepare()
    with pytest.raises(RuntimeError, match="prepare"):
        _ = shower.parameters


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("exit", "DelphesPythia8 failed: DelphesPythia8 exited with status 1"),
        (
            "abort",
            "DelphesPythia8 gave up after too many failed events "
            "(Main:timesAllowErrors)",
        ),
    ],
    ids=["exit-status", "gave-up"],
)
def test_shower_records_a_failed_run_of_delphes_pythia8(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    message: str,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    task = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    monkeypatch.setenv("FAKE_DP8_FAIL", failure)
    with pytest.raises(ProgramError, match=re.escape(message)):
        task.run()
    record = task.record
    assert record is not None and record.latest_run.status is RunStatus.FAILED
    assert not (task.task_dir / "events.lhe").exists()
    monkeypatch.delenv("FAKE_DP8_FAIL")
    assert task.run().is_done


def test_a_job_lists_and_clears_what_its_stages_set_aside(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import omphjc.jobs.task as task_module

    with monkeypatch.context() as killed_before_sealing:
        killed_before_sealing.setattr(task_module, "seal", lambda *_: None)
        MadGraphGeneration(
            production.job("HToBB", 1),
            n_events=10,
            program_paths={"madgraph": mg5_path},
        ).run()
    job = production.job("HToBB", 1)
    assert job.set_aside_folders() == []
    record = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    ).run(force=True)
    assert record.latest_run.set_aside is not None
    assert record.latest_run.set_aside.startswith("generate-madgraph/omphjc-set-aside/")
    folders = job.set_aside_folders()
    assert [job.relative_path(folder.path) for folder in folders] == [
        record.latest_run.set_aside
    ]
    sizes = {folder: folder.size() for folder in folders}
    assert sizes[folders[0]] > 0
    other_process = FileLock(job.job_dir / "generate-madgraph" / LOCK_FILE)
    assert other_process.acquire()
    with pytest.raises(TaskLockedError, match='The task "generate-madgraph" of '):
        job.clear_set_aside_folders()
    assert job.clear_set_aside_folders(dry_run=True) == sizes
    assert job.set_aside_folders() == folders
    other_process.release()
    measure = SetAsideFolder.size

    def measure_while_a_run_starts(folder: SetAsideFolder) -> int:
        with pytest.raises(TaskLockedError):
            MadGraphGeneration(
                job, n_events=10, program_paths={"madgraph": mg5_path}
            ).run(force=True)
        return measure(folder)

    with monkeypatch.context() as measuring:
        measuring.setattr(SetAsideFolder, "size", measure_while_a_run_starts)
        assert job.clear_set_aside_folders() == sizes
    assert job.set_aside_folders() == []
    (task,) = job.tasks()
    assert not (task.task_dir / "omphjc-set-aside").exists()
    assert task.status is TaskStatus.DONE


@TASK_REGISTRY.register
class FakeSimulation(Task):
    """A simulation task for tests, which writes one small file and no events."""

    stage: ClassVar[Stage] = SIMULATE_STAGE
    tool: ClassVar[str] = "fake-simulator"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        EVENTS_INPUT: UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT)
    }

    def run_protocol(self, programs: ProgramSession) -> RunResult:
        events = self.inputs[EVENTS_INPUT]
        self.task_dir.mkdir(parents=True, exist_ok=True)
        output_path = self.task_dir / "simulated.txt"
        output_path.write_text(f"{events.path.name} {self.job.seed}")
        programs.log_path.write_text("simulated")
        output = TaskFile(
            task=self.name,
            path=output_path,
            fingerprint="text-v1:abc",
            n_bytes=output_path.stat().st_size,
        )
        return RunResult(
            outputs={"out": output},
            metadata={"input_format": events.format.format_name},
        )


class FakePairedSimulation(FakeSimulation):
    """A simulation task for tests that reads the events of two shower tasks."""

    tool: ClassVar[str] = "pair"
    requires: ClassVar[Mapping[str, TaskInput]] = {
        input_name: UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT)
        for input_name in ("events", "pileup")
    }


def _record_showered_events(job: Job, tag: str | None = None) -> TaskFile:
    """Record a done task of the shower stage of `job`.

    Return its events as a task that reads them takes them, with their format.
    """
    identity = TaskIdentity("shower", "fake", tag)
    events_path = _task(job, identity).outputs[EVENTS_OUTPUT].path

    def body(programs: ProgramSession) -> RunResult:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        events_path.write_text("events")
        fingerprint = f"{DelphesROOTFile.format_name}-v1:abc"
        events = _recorded(identity, EVENTS_OUTPUT, events_path, 6, fingerprint)
        return RunResult(outputs={EVENTS_OUTPUT: events})

    record = _run_task(job, identity, {}, body)
    return replace(record.outputs[EVENTS_OUTPUT], format=DelphesROOTFile)


def _lhe_text(n_events: int | None) -> str:
    """Return an LHE file of MadGraph with `n_events` empty events.

    Its header gives `n_events` as the event count, or no event count when
    `n_events` is ``None``; the file then holds one event.
    """
    banner = BANNER_PATH.read_text().removesuffix("</LesHouchesEvents>\n")
    count_line = r"(#\s*Number of Events\s*:\s*)\d+\n"
    if n_events is None:
        banner = re.sub(count_line, "", banner)
    else:
        banner = re.sub(count_line, rf"\g<1>{n_events}\n", banner)
    events = "<event>\n</event>\n" * (1 if n_events is None else n_events)
    return banner + events + "</LesHouchesEvents>\n"


def _record_generated_events(
    job: Job, n_events: int | None, tag: str | None = None
) -> TaskFile:
    """Record a done task of the generate stage of `job`, tagged `tag`.

    Return its events as a task that reads them takes them, with their format.
    The event file is an LHE file of `n_events` events (:func:`_lhe_text`). A
    second call with the same tag replaces the first.
    """
    identity = TaskIdentity("generate", "fake", tag)
    events_path = _task(job, identity).outputs[EVENTS_OUTPUT].path

    def body(programs: ProgramSession) -> RunResult:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        events_path.write_text(_lhe_text(n_events))
        fingerprint = f"{LHEFile.format_name}-v1:a"
        n_bytes = events_path.stat().st_size
        events = _recorded(identity, EVENTS_OUTPUT, events_path, n_bytes, fingerprint)
        return RunResult(outputs={EVENTS_OUTPUT: events})

    record = _run_task(job, identity, {}, body, force=True)
    return replace(record.outputs[EVENTS_OUTPUT], format=LHEFile)


def test_a_task_reads_the_only_task_of_the_class_of_its_input(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    task = FakeSimulation(job)
    assert task.upstream == ()
    assert task.input_tasks == {}
    task.prepare()
    upstream_identities = {
        name: source.task.identity for name, source in task.input_sources.items()
    }
    assert upstream_identities == {EVENTS_INPUT: TASK_FAKE_SHOWER}
    record = task.run()
    assert task.inputs == {EVENTS_INPUT: events}
    assert task.inputs[EVENTS_INPUT].format is DelphesROOTFile
    assert record.is_done
    assert record.parameters == {}
    assert record.inputs == {EVENTS_INPUT: replace(events, format=None)}
    assert record.metadata == {"input_format": "delphes_root"}
    assert record.identity == TaskIdentity("simulate", "fake-simulator")
    assert task.task_dir == job.job_dir / "simulate-fake-simulator"
    assert (task.task_dir / "simulated.txt").read_text() == f"events.dat {job.seed}"
    assert task.latest_log.read_text() == "simulated"
    assert FakeSimulation(job).run() == record


def test_a_shower_has_the_same_parameters_for_any_event_count_of_its_input(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    for n_events in (25, 50):
        _record_generated_events(job, n_events)
        shower = PythiaShower(job)
        shower.prepare()
        assert shower.parameters == _shower_parameters(job)


def test_events_of_another_generator_only_need_the_matching_on(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_generated_events(job, 5)
    cone = {"JetMatching:coneRadius": 0.8}
    with pytest.raises(ValueError, match="^Pythia ignores JetMatching:coneRadius"):
        PythiaShower(job, settings=cone).prepare()
    for given in ({"JetMatching:merge": False}, {**cone, "JetMatching:merge": True}):
        shower = PythiaShower(job, settings=given)
        shower.prepare()
        assert shower.parameters == _shower_parameters(job, given)
        assert shower.settings.derived == {}


def test_a_shower_refuses_an_input_whose_header_gives_no_events(
    production: MCProduction, delphes_pythia8_path: Path
) -> None:
    job = production.job("HToBB", 1)
    remedy = 'run the task "generate-fake" with --force to make the events again'
    events = _record_generated_events(job, None)
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    no_count = (
        f"shower-pythia cannot read the number of events ({events.path} holds no "
        f"valid MadGraph banner: the event count is missing); {remedy}"
    )
    shower.prepare()
    with pytest.raises(ValueError, match=f"^{re.escape(no_count)}$"):
        shower.validate_run()
    events = _record_generated_events(job, 0)
    shower.prepare()
    no_events = (
        "shower-pythia has no events to shower: the header of "
        f"{events.path} gives none; {remedy}"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(no_events)}$"):
        shower.validate_run()


@pytest.mark.parametrize("is_record_removed", [False, True])
def test_a_shower_names_the_task_that_it_read_its_events_from(
    production: MCProduction, delphes_pythia8_path: Path, is_record_removed: bool
) -> None:
    job = production.job("HToBB", 1)
    _record_generated_events(job, None)
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    shower.prepare()
    _record_generated_events(job, 10, tag="again")
    if is_record_removed:
        generation_dir = job.task_dir(TaskIdentity("generate", "fake"))
        (generation_dir / TaskRecord.file_name).unlink()
    remedy = 'run the task "generate-fake" with --force to make the events again'
    with pytest.raises(ValueError, match=f"{re.escape(remedy)}$"):
        shower.validate_run()


def test_a_shower_reads_an_uncompressed_event_file_and_deletes_its_copy(
    production: MCProduction, delphes_pythia8_path: Path, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    _record_generated_events(job, 1)
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    shower.task_dir.mkdir(parents=True)
    log_path = tmp_path / "run.log"
    programs = ProgramSession(
        shower.task_dir, log_path, program_paths=shower.find_software().program_paths
    )
    shower.prepare()
    shower.validate_run()
    with programs.opened():
        shower.execute(programs)
    assert ShowerStatistics.from_log(log_path.read_text()).events_read == 1
    assert not (shower.task_dir / "events.lhe").exists()


def test_a_shower_refuses_events_whose_gzip_data_is_damaged_and_deletes_its_copy(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_MG5_EVENTS", "5000")
    job = production.job("HToBB", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    events_path = generation.outputs[EVENTS_OUTPUT].path
    packed = bytearray(events_path.read_bytes())
    packed[-8:-4] = bytes(4)  # the CRC-32 of the trailer (RFC 1952, section 2.3)
    events_path.write_bytes(packed)
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    shower.task_dir.mkdir(parents=True)
    programs = ProgramSession(
        shower.task_dir,
        tmp_path / "run.log",
        program_paths=shower.find_software().program_paths,
    )
    shower.prepare()
    shower.validate_run()
    message = f"{events_path} is not a valid gzip file: CRC check failed 0x0 != "
    with (
        programs.opened(),
        pytest.raises(InvalidFileError, match=f"^{re.escape(message)}"),
    ):
        shower.execute(programs)
    assert not (shower.task_dir / "events.lhe").exists()


def _upstream_task_names(task: Task) -> dict[str, str]:
    """Return the name of the task that each input of `task` is read from."""
    return {name: source.task.name for name, source in task.input_sources.items()}


def test_a_task_is_made_before_its_upstream_task_and_finds_it_when_prepared(
    production: MCProduction, assert_task_left_out: Callable[[Job, str, Path], None]
) -> None:
    job = production.job("HToBB", 1)
    task = FakeSimulation(job)
    reads = "simulate-fake-simulator reads its events input from a FakeShower task"
    no_task = f"{reads}, and {job.job_dir} has none. Run a shower task "
    no_task += "first; omphjc shower lists its tools."
    for find in (task.prepare, task.run):
        with pytest.raises(ValueError, match=f"^{re.escape(no_task)}$"):
            find()
    assert_task_left_out(job, task.name, job.job_dir)
    events = _record_showered_events(job)
    task.prepare()
    assert task.inputs == {EVENTS_INPUT: events}
    _record_showered_events(job, tag="tune-a")
    several = (
        f"{reads}, and {job.job_dir} has several (shower-fake, shower-fake-tune-a). "
        "Name the one to read with --upstream, as in --upstream shower-fake."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(several)}$"):
        task.prepare()
    with pytest.raises(RuntimeError, match="are not set"):
        _ = task.inputs
    assert task.upstream == ()


def test_a_task_reads_the_task_its_upstream_names_when_its_class_has_several(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    tuned_events = _record_showered_events(job, tag="tune-a")
    named = FakeSimulation(job, upstream=["shower-fake-tune-a"])
    record = named.run()
    assert record.inputs == {EVENTS_INPUT: replace(tuned_events, format=None)}
    by_input = FakeSimulation(job, input_tasks={EVENTS_INPUT: "shower-fake-tune-a"})
    assert job.tasks("simulate") == [by_input]
    assert by_input.run() == record


def test_a_task_made_again_reads_the_task_that_its_record_names(
    production: MCProduction, tmp_path: Path
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    record = FakeSimulation(job).run()
    _record_showered_events(job, tag="tune-a")
    again = FakeSimulation(job)
    again.prepare()
    assert _upstream_task_names(again) == {EVENTS_INPUT: "shower-fake"}
    assert again.run() == record
    assert again.upstream == ()
    assert again.input_tasks == {}
    named = FakeSimulation(job, upstream=["shower-fake-tune-a"])
    named.prepare()
    assert _upstream_task_names(named) == {EVENTS_INPUT: "shower-fake-tune-a"}
    (job.job_dir / "shower-fake").rename(tmp_path / "shower-fake")
    again.prepare()
    assert _upstream_task_names(again) == {EVENTS_INPUT: "shower-fake-tune-a"}
    from_record = job.get_task(again.name)
    assert from_record.upstream == ()
    assert from_record.input_tasks == {EVENTS_INPUT: "shower-fake"}
    gone = f"{job.job_dir} has no task named shower-fake"
    with pytest.raises(ValueError, match=re.escape(gone)):
        from_record.prepare()


def test_an_input_whose_record_names_no_task_looks_for_the_only_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    task = FakeSimulation(job)
    record = task.run()
    _record_showered_events(job, tag="tune-a")
    declaration = task.requires[EVENTS_INPUT]
    assert isinstance(declaration, UpstreamInput)
    recorded = replace(record.inputs[EVENTS_INPUT], task=None, output=None)
    with pytest.raises(ValueError, match="has several"):
        declaration.upstream_task_name(EVENTS_INPUT, task, recorded, task.job.records())


def test_a_task_refuses_a_recorded_upstream_task_of_another_class(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    task = FakeSimulation(job)
    task.run()
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    written = json.loads(task.record_path.read_text())
    written["inputs"][EVENTS_INPUT]["task"] = TASK_X.name
    task.record_path.write_text(json.dumps(written))
    with pytest.raises(ValueError) as refusal:
        task.prepare()
    assert str(refusal.value) == (
        "simulate-fake-simulator reads its events input from a FakeShower task, but "
        "x-fake is a FakeX task. Name a FakeShower task with --upstream."
    )


def test_a_task_made_from_a_record_that_names_no_task_finds_its_upstream_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    task = FakeSimulation(job)
    task.run()
    written = json.loads(task.record_path.read_text())
    written["inputs"][EVENTS_INPUT].update(task=None, output=None)
    task.record_path.write_text(json.dumps(written))
    from_record = job.get_task(task.name)
    assert from_record == task
    for made in (task, from_record):
        made.prepare()
        assert made.inputs == {EVENTS_INPUT: events}


def test_a_task_whose_run_failed_reads_the_task_its_record_names(
    production: MCProduction,
) -> None:
    class FailingSimulation(FakeSimulation):
        def run_protocol(self, programs: ProgramSession) -> RunResult:
            raise RuntimeError("the simulation failed")

    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    with pytest.raises(RuntimeError, match="the simulation failed"):
        FailingSimulation(job).run()
    _record_showered_events(job, tag="tune-a")
    retry = FakeSimulation(job)
    retry.prepare()
    assert _upstream_task_names(retry) == {EVENTS_INPUT: "shower-fake"}
    assert retry.inputs == {EVENTS_INPUT: events}


def test_a_task_finds_an_input_that_upstream_leaves_out_beside_one_it_names(
    production: MCProduction,
) -> None:
    class ShowerAndGenerationReader(FakeTask):
        stage: ClassVar[Stage] = X_STAGE
        tool: ClassVar[str] = "two-readers"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            EVENTS_INPUT: UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT),
            "pileup": UpstreamInput(task=FakeGeneration, name=EVENTS_OUTPUT),
        }

    job = production.job("HToBB", 1)
    shower_events = _record_showered_events(job)
    generated_events = _record_generated_events(job, 10)
    task = ShowerAndGenerationReader(job, upstream=["shower-fake"])
    task.prepare()
    assert task.inputs == {EVENTS_INPUT: shower_events, "pileup": generated_events}
    _record_generated_events(job, 10, tag="b")
    several = "has several (generate-fake, generate-fake-b)"
    with pytest.raises(ValueError, match=re.escape(several)):
        task.prepare()
    with pytest.raises(RuntimeError, match="are not set"):
        _ = task.inputs
    assert task.upstream == ("shower-fake",)
    both = ShowerAndGenerationReader(job, upstream=["shower-fake", "generate-fake-b"])
    both.prepare()
    assert _upstream_task_names(both) == {
        EVENTS_INPUT: "shower-fake",
        "pileup": "generate-fake-b",
    }


def test_a_task_refuses_its_own_unreadable_record_when_it_chooses_an_upstream_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    task = FakeSimulation(job)
    task.record_path.parent.mkdir(parents=True)
    task.record_path.write_text("{")
    with pytest.raises(FileReadError, match="is not a valid JSON file"):
        task.prepare()
    named = FakeSimulation(job, input_tasks={EVENTS_INPUT: "shower-fake"})
    named.prepare()
    assert named.input_sources[EVENTS_INPUT].task.name == "shower-fake"


def test_a_forced_run_uses_one_version_of_its_recorded_suppliers(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _record_showered_events(job, tag="second")
    original = {"events": "shower-fake", "pileup": "shower-fake-second"}
    FakePairedSimulation(job, input_tasks=original).run()
    consumer = FakePairedSimulation(job)
    path = consumer.record_path
    updated = json.loads(path.read_text())
    inputs = updated["inputs"]
    inputs["events"], inputs["pileup"] = inputs["pileup"], inputs["events"]
    replacement = path.with_suffix(".next")
    replacement.write_text(json.dumps(updated))
    read = Job.get_task_record

    def read_then_replace(self: Job, name: str, **options: bool) -> TaskRecord | None:
        record = read(self, name, **options)
        if name == consumer.name and replacement.exists():
            replacement.replace(path)
        return record

    monkeypatch.setattr(Job, "get_task_record", read_then_replace)
    consumer.run(force=True)
    written = job.get_task_record(consumer.name)
    assert {slot: file.task for slot, file in written.inputs.items()} == original


def test_a_task_reads_its_own_record_once_to_choose_all_its_upstream_tasks(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _record_showered_events(job, tag="second")
    named = {"events": "shower-fake", "pileup": "shower-fake-second"}
    FakePairedSimulation(job, input_tasks=named).run()
    read_names = []
    get_task_record = Job.get_task_record

    def counted_get_task_record(
        self: Job, name: str, **options: bool
    ) -> TaskRecord | None:
        read_names.append(name)
        return get_task_record(self, name, **options)

    monkeypatch.setattr(Job, "get_task_record", counted_get_task_record)
    pileup = {"pileup": "shower-fake-second"}
    for fields, n_reads in (
        ({}, 1),
        ({"input_tasks": pileup}, 1),
        ({"input_tasks": named}, 0),
        ({"upstream": ["shower-fake"]}, 0),
        ({"upstream": ["shower-fake"], "input_tasks": pileup}, 0),
    ):
        task = FakePairedSimulation(job, **fields)
        read_names.clear()
        task.prepare()
        assert task.input_sources.keys() == named.keys()
        assert read_names.count(task.name) == n_reads


def test_a_task_keeps_a_copy_of_the_upstream_tasks_it_is_given(
    production: MCProduction,
) -> None:
    names = ["shower-fake-tune-a", "generate-fake", "shower-fake-tune-a"]
    by_input = {EVENTS_INPUT: "shower-fake"}
    task = FakeSimulation(
        production.job("HToBB", 1), upstream=names, input_tasks=by_input
    )
    names.append("shower-other")
    by_input[EVENTS_INPUT] = "shower-other"
    assert task.upstream == ("generate-fake", "shower-fake-tune-a")
    assert task.input_tasks == {EVENTS_INPUT: "shower-fake"}


def test_a_task_refuses_one_string_as_its_upstream(production: MCProduction) -> None:
    with pytest.raises(TypeError) as refusal:
        FakeSimulation(production.job("HToBB", 1), upstream="shower-fake")
    assert str(refusal.value) == (
        "The upstream of the simulate-fake-simulator task is a list of task names, "
        "such as upstream=['shower-fake'], not one string."
    )


def test_a_task_refuses_a_mapping_as_its_upstream(production: MCProduction) -> None:
    with pytest.raises(TypeError) as refusal:
        FakeSimulation(
            production.job("HToBB", 1), upstream={EVENTS_INPUT: "shower-fake-tune-a"}
        )
    assert str(refusal.value) == (
        "The upstream of the simulate-fake-simulator task is a list of task names, "
        "not a mapping by input. Name the task of each input in input_tasks "
        "instead, as in input_tasks={'events': 'shower-fake-tune-a'}."
    )


def test_a_task_is_not_made_from_a_record_whose_settings_name_upstream_tasks(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    simulation = FakeSimulation(job)
    simulation.run()
    record = json.loads(simulation.record_path.read_text())
    record["run_options"]["upstream"] = ["shower-fake"]
    simulation.record_path.write_text(json.dumps(record))
    with pytest.raises(ValueError) as refusal:
        job.get_task(simulation.name)
    assert str(refusal.value) == (
        "The record of the simulate-fake-simulator task of job 1 of HToBB is "
        "invalid: `run_options.upstream` is not a run option of FakeSimulation. Run "
        "omphjc simulate fake-simulator with --force to make the task again."
    )


def test_a_task_made_from_its_record_equals_the_task_that_names_each_input_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    unnamed = FakeSimulation(job)
    unnamed.run()
    by_input = FakeSimulation(job, input_tasks={EVENTS_INPUT: "shower-fake"})
    by_name = FakeSimulation(job, upstream=["shower-fake"])
    from_record = job.get_task(unnamed.name)
    for task in (unnamed, by_input, by_name, from_record):
        task.prepare()
        assert task.identity == unnamed.identity
    assert from_record == by_input
    assert from_record != by_name
    assert from_record != unnamed


def test_a_class_of_task_sees_only_the_named_upstream_tasks_in_its_base_directories(
    production: MCProduction,
) -> None:
    class Simulation(FakeSimulation):
        @cached_property
        def base_dirs(self) -> BaseDirectories:
            base_dirs = super().base_dirs
            for name, upstream_name in self.input_tasks.items():
                base_dirs = base_dirs.with_dir(name, self.job_dir / upstream_name)
            return base_dirs

    job = production.job("HToBB", 1)
    _record_showered_events(job)
    named = Simulation(job, input_tasks={EVENTS_INPUT: "shower-fake"})
    assert named.base_dirs.get_dir(EVENTS_INPUT) == job.job_dir / "shower-fake"
    found = Simulation(job)
    found.prepare()
    assert _upstream_task_names(found) == {EVENTS_INPUT: "shower-fake"}
    unknown = 'there is no base directory named "events"'
    with pytest.raises(ValueError, match=re.escape(unknown)):
        found.base_dirs.get_dir(EVENTS_INPUT)


def test_a_job_names_the_tasks_of_a_class_from_their_identities(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job, tag="tune-a")
    _record_showered_events(job)
    other = TaskIdentity("study", "unregistered")
    other_path = job.task_dir(other) / TaskRecord.file_name
    other_path.parent.mkdir(parents=True)
    _record(other, {}, {}, (_run("done"),), RunResult()).write(other_path)
    misfit_path = job.task_dir(TaskIdentity("shower", "fake", "misfit"))
    misfit = json.loads((job.job_dir / "shower-fake" / "task.json").read_text())
    misfit["identity"]["tag"] = "misfit"
    misfit["run_options"]["unknown_setting"] = 1
    misfit_path.mkdir()
    (misfit_path / TaskRecord.file_name).write_text(json.dumps(misfit))
    shower_names = ["shower-fake", "shower-fake-misfit", "shower-fake-tune-a"]
    assert job.task_names(of=FakeShower) == shower_names
    assert job.task_names(of=FakeSimulation) == []
    unknown = "`run_options.unknown_setting` is not a run option of FakeShower"
    with pytest.raises(ValueError, match=re.escape(unknown)):
        job.tasks("shower")
    hyphenated = production.job("HToBB", 2)
    _run_task(hyphenated, TaskIdentity("x", "fake-tune-a"), {}, lambda _: RunResult())
    assert hyphenated.task_names(of=OtherToolX) == ["x-fake-tune-a"]
    assert hyphenated.task_names(of=FakeX) == []
    tagged = production.job("HToBB", 3)
    _run_task(tagged, TaskIdentity("x", "fake", "tune-a"), {}, lambda _: RunResult())
    assert tagged.task_names(of=FakeX) == ["x-fake-tune-a"]
    assert tagged.task_names(of=OtherToolX) == []


def test_a_task_refuses_an_input_that_names_no_output_of_its_upstream_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)

    class SummaryReader(FakeTask):
        stage: ClassVar[Stage] = X_STAGE
        tool: ClassVar[str] = "summary-reader"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            EVENTS_INPUT: UpstreamInput(task=FakeShower, name="summary")
        }

    refusal = (
        "x-summary-reader reads the summary output of the shower-fake task of "
        f"{job.job_dir}, but that task has only the outputs ['events']. Name an "
        "output of that task in the events input of SummaryReader."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        SummaryReader(job).run()


def test_an_input_reads_the_output_that_it_names(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)

    class PileupReader(FakeTask):
        stage: ClassVar[Stage] = X_STAGE
        tool: ClassVar[str] = "pileup-reader"
        requires: ClassVar[Mapping[str, TaskInput]] = {
            "pileup": UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT)
        }

    reader = PileupReader(job)
    reader.prepare()
    assert reader.inputs == {"pileup": events}


def test_the_inputs_of_a_task_are_refused_until_it_is_prepared(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    task = FakeSimulation(job)
    refusal = (
        'The inputs of the task "simulate-fake-simulator" are not set. Call '
        "prepare() before reading them."
    )
    with pytest.raises(RuntimeError, match=f"^{re.escape(refusal)}$"):
        _ = task.inputs
    with pytest.raises(RuntimeError, match="^The input sources of the task"):
        _ = task.input_sources
    task.prepare()
    assert task.inputs == {EVENTS_INPUT: events}


def test_a_copy_of_a_prepared_task_is_equal_and_not_prepared(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    task = FakeSimulation(job)
    task.prepare()
    copy = replace(task)
    assert copy == task
    assert repr(copy) == repr(task)
    for name in ("inputs", "input_sources"):
        with pytest.raises(RuntimeError, match="are not set"):
            getattr(copy, name)


def test_a_task_whose_upstream_task_is_not_done_is_left_without_inputs(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    task = FakeSimulation(job)
    task.prepare()
    events.path.unlink()
    not_done = "The shower-fake task of .* has not run to completion"
    with pytest.raises(ValueError, match=not_done):
        task.prepare()
    with pytest.raises(RuntimeError, match="are not set"):
        _ = task.inputs
    with pytest.raises(RuntimeError, match="are not set"):
        _ = task.input_sources
    with pytest.raises(ValueError, match=not_done):
        task.run()
    assert task.record is None


def test_a_task_reads_the_record_of_its_upstream_task_when_it_is_prepared(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    assert events.task is not None
    task = FakeSimulation(job, input_tasks={EVENTS_INPUT: events.task})
    read_names = []
    get_task_record = Job.get_task_record

    def counted_get_task_record(
        self: Job, name: str, **options: bool
    ) -> TaskRecord | None:
        read_names.append(name)
        return get_task_record(self, name, **options)

    monkeypatch.setattr(Job, "get_task_record", counted_get_task_record)
    task.prepare()
    assert read_names == [events.task]
    events_file = task.inputs[EVENTS_INPUT]
    assert (events_file.path, events_file.fingerprint) == (
        events.path,
        events.fingerprint,
    )
    read_names.clear()
    unnamed = FakeSimulation(job)
    unnamed.prepare()
    assert read_names == [unnamed.name, events.task]


def test_two_inputs_that_read_one_task_read_its_record_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    assert events.task is not None
    task = FakePairedSimulation(job, upstream=[events.task])
    read_names = []
    get_task_record = Job.get_task_record

    def counted_get_task_record(
        self: Job, name: str, **options: bool
    ) -> TaskRecord | None:
        read_names.append(name)
        return get_task_record(self, name, **options)

    monkeypatch.setattr(Job, "get_task_record", counted_get_task_record)
    task.prepare()
    assert task.inputs == {"events": events, "pileup": events}
    assert read_names == [events.task]
    read_names.clear()
    assert _upstream_task_names(task) == {"events": events.task, "pileup": events.task}
    sources = task.input_sources
    assert sources["events"].task is sources["pileup"].task
    assert sources["pileup"].record.outputs[EVENTS_OUTPUT].path == events.path
    assert read_names == []


def test_two_inputs_that_read_one_task_take_one_version_of_its_record(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    assert events.task is not None and events.fingerprint is not None
    record_path = job.task_dir(TASK_FAKE_SHOWER) / TaskRecord.file_name
    later_fingerprint = events.fingerprint.replace("abc", "def")
    read = TaskRecord.read

    def read_then_replace(path: Path, *, required: bool = True) -> TaskRecord | None:
        record = read(path, required=required)
        if path == record_path:
            written = json.loads(path.read_text())
            outputs = written["result"]["outputs"]
            outputs[EVENTS_OUTPUT]["fingerprint"] = later_fingerprint
            path.write_text(json.dumps(written))
        return record

    monkeypatch.setattr(TaskRecord, "read", staticmethod(read_then_replace))
    task = FakePairedSimulation(job, upstream=[events.task])
    task.prepare()
    assert task.inputs == {"events": events, "pileup": events}
    source = task.input_sources["pileup"]
    assert source.record.outputs[EVENTS_OUTPUT].fingerprint == events.fingerprint
    later_events = replace(events, fingerprint=later_fingerprint)
    task.prepare()
    assert task.inputs == {"events": later_events, "pileup": later_events}
    current = task.input_sources["pileup"]
    assert current.record.outputs[EVENTS_OUTPUT].fingerprint == later_fingerprint


def test_a_task_is_prepared_when_its_record_is_written_during_the_preparation(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    task = FakeSimulation(job)
    get_task_record = Job.get_task_record

    def read_then_write(self: Job, name: str, **options: bool) -> TaskRecord | None:
        record = get_task_record(self, name, **options)
        if name == task.name and record is None:
            task.record_path.parent.mkdir(parents=True, exist_ok=True)
            _record(task.identity, {}, {}, (_run("failed"),)).write(task.record_path)
        return record

    monkeypatch.setattr(Job, "get_task_record", read_then_write)
    task.prepare()
    assert task.inputs == {EVENTS_INPUT: events}
    task.record_path.unlink()
    assert _upstream_task_names(task) == {EVENTS_INPUT: events.task}


def test_a_record_that_is_gone_after_the_search_stops_the_preparation(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _record_showered_events(job, tag="second")
    second = TaskIdentity("shower", "fake", "second")
    record_path = job.task_dir(second) / TaskRecord.file_name
    hidden_path = record_path.with_name("hidden.json")
    get_task_record = Job.get_task_record
    hidden_reads = []

    def read_while_hidden(self: Job, name: str, **options: bool) -> TaskRecord | None:
        if name != second.name or hidden_reads:
            return get_task_record(self, name, **options)
        hidden_reads.append(name)
        record_path.rename(hidden_path)
        try:
            return get_task_record(self, name, **options)
        finally:
            hidden_path.rename(record_path)

    monkeypatch.setattr(Job, "get_task_record", read_while_hidden)
    task = FakeSimulation(job)
    gone = f"{job.job_dir} has no task named {second.name}: "
    with pytest.raises(ValueError, match=f"^{re.escape(gone)}"):
        task.run()
    assert hidden_reads == [second.name]
    assert task.record is None
    assert job.task_names(of=FakeShower) == ["shower-fake", second.name]


def test_a_task_refuses_the_records_of_another_job(production: MCProduction) -> None:
    job = production.job("HToBB", 1)
    other_job = production.job("HToBB", 2)
    events = _record_showered_events(job)
    _record_showered_events(other_job)
    assert events.task is not None
    shower = job.get_task(events.task)
    record = shower.require_done()
    refusal = (
        f"The shower-fake task of {job.job_dir} was given the task records of "
        f"another job, {other_job.job_dir}. Give the records of its own job, or "
        "none."
    )
    for refused in (
        lambda: shower.require_done(other_job.records()),
        lambda: shower.cached_outputs(other_job.records()),
        lambda: shower.validate_current_inputs(record, other_job.records()),
    ):
        with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
            refused()
    same_job = production.job("HToBB", 1)
    assert same_job is not job
    assert shower.cached_outputs(same_job.records()) == shower.cached_outputs()


def test_a_task_of_upstream_that_no_input_reads_is_refused_before_an_output_is_read(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record = _record(TASK_FAKE_SHOWER, {}, {}, (_run("failed"),))
    job.task_dir(TASK_FAKE_SHOWER).mkdir(parents=True)
    record.write(job.task_dir(TASK_FAKE_SHOWER) / TaskRecord.file_name)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    not_done = (
        f"The shower-fake task of {job.job_dir} has not run to completion; run "
        "omphjc shower fake first"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(not_done)}$"):
        FakeSimulation(job, upstream=["shower-fake"]).prepare()
    unread = (
        "The simulate-fake-simulator task names x-fake in upstream, but x-fake is "
        "not a FakeShower task. Name a FakeShower task, or leave it out of upstream."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(unread)}$"):
        FakeSimulation(job, upstream=["shower-fake", "x-fake"]).prepare()


def test_the_inputs_of_a_task_are_those_of_its_latest_preparation(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    first = _record_generated_events(job, 25)
    shower = PythiaShower(job)
    shower.prepare()
    assert shower.inputs[EVENTS_INPUT] == first
    second = _record_generated_events(job, 50)
    assert second != first
    assert shower.inputs[EVENTS_INPUT] == first
    shower.prepare()
    assert shower.inputs[EVENTS_INPUT] == second


def test_a_task_loads_an_output_of_its_upstream_task_in_the_format_of_that_output(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    shower = PythiaShower(job)
    shower.prepare()
    generated = shower.inputs[EVENTS_INPUT]
    generation = MadGraphGeneration(job, n_events=10).require_done()
    assert generated == replace(generation.outputs[EVENTS_OUTPUT], format=LHEFile)
    assert generated.load().fingerprint() == generated.fingerprint
    simulation = DelphesSimulation(job)
    simulation.prepare()
    showered = simulation.inputs[EVENTS_INPUT]
    shower_events = shower.require_done().outputs[EVENTS_OUTPUT]
    assert showered == replace(shower_events, format=DelphesROOTFile)
    events = showered.load()
    assert isinstance(events, DelphesROOTFile)
    assert events.path == showered.path
    assert events.fingerprint() == showered.fingerprint


def test_an_input_is_one_of_its_kinds() -> None:
    with pytest.raises(TypeError, match="TaskInput is a base class"):
        TaskInput()


def test_a_run_must_make_every_output_of_its_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    without_events = "shower-fake declares the output events, but its run made none"
    with pytest.raises(ValueError, match=without_events):
        _run_task(job, TASK_FAKE_SHOWER, {}, lambda *_: _make_output(job))
    assert _task(job, TASK_FAKE_SHOWER).record.latest_run.status == "failed"


def test_a_task_refuses_an_upstream_that_does_not_fit_its_inputs(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    other_class = FakeSimulation(job, input_tasks={EVENTS_INPUT: "x-fake"})
    with pytest.raises(ValueError) as refusal:
        other_class.run()
    assert str(refusal.value) == (
        "simulate-fake-simulator reads its events input from a FakeShower task, but "
        "x-fake is a FakeX task. Name a FakeShower task with --upstream."
    )
    missing = FakeSimulation(job, input_tasks={EVENTS_INPUT: "shower-other"})
    with pytest.raises(
        ValueError, match=f"{job.job_dir} has no task named shower-other"
    ):
        missing.run()
    with pytest.raises(ValueError) as refusal:
        FakeSimulation(job, input_tasks={"pileup": "shower-fake"})
    assert str(refusal.value) == (
        "The simulate-fake-simulator task reads the inputs ['events'] from upstream "
        "tasks, but a task is named for ['pileup']. Leave those out of --upstream."
    )
    with pytest.raises(
        ValueError, match="The x-fake task reads no input from an upstream task"
    ):
        FakeX(job, input_tasks={EVENTS_INPUT: "shower-fake"})
    assert job.tasks("simulate") == []


def test_a_task_refuses_a_task_of_upstream_that_no_input_reads(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _record_showered_events(job, tag="tune-a")
    _run_task(job, TASK_X, {}, lambda programs: _make_output(job))
    names = "The simulate-fake-simulator task names {} in upstream"
    other_class = FakeSimulation(job, upstream=["shower-fake", "x-fake"])
    missing = FakeSimulation(job, upstream=["shower-fake", "shower-other"])
    for task, refused in (
        (
            other_class,
            names.format("x-fake") + ", but x-fake is not a FakeShower task. Name "
            "a FakeShower task, or leave it out of upstream.",
        ),
        (missing, f"{job.job_dir} has no task named shower-other: "),
    ):
        for find in (task.prepare, task.run):
            with pytest.raises(ValueError, match=f"^{re.escape(refused)}"):
                find()
        with pytest.raises(RuntimeError, match="are not set"):
            _ = task.inputs
    no_input_left = ", but has no input left to read it. Leave it out of upstream."
    named_by_input = FakeSimulation(
        job, upstream=["shower-fake"], input_tasks={EVENTS_INPUT: "shower-fake-tune-a"}
    )
    with pytest.raises(ValueError) as refusal:
        named_by_input.prepare()
    assert str(refusal.value) == names.format("shower-fake") + no_input_left
    with pytest.raises(ValueError) as refusal:
        FakeX(job, upstream=["shower-fake"]).prepare()
    assert str(refusal.value) == (
        "The x-fake task names shower-fake in upstream" + no_input_left
    )
    assert job.tasks("simulate") == []


def test_a_task_refuses_several_tasks_of_upstream_for_one_input(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    _record_showered_events(job, tag="tune-a")
    task = FakeSimulation(job, upstream=["shower-fake-tune-a", "shower-fake"])
    several = (
        "simulate-fake-simulator reads its events input from one FakeShower task, "
        "and its upstream names several (shower-fake, shower-fake-tune-a). Name the "
        "one for this input, as in --upstream events=shower-fake."
    )
    with pytest.raises(ValueError) as refusal:
        task.prepare()
    assert str(refusal.value) == several


def test_one_task_of_upstream_is_read_by_every_input_of_its_class(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    _record_showered_events(job)
    second_events = _record_showered_events(job, tag="second")
    shared = FakePairedSimulation(job, upstream=["shower-fake-second"])
    shared.prepare()
    assert _upstream_task_names(shared) == {
        "events": "shower-fake-second",
        "pileup": "shower-fake-second",
    }
    assert shared.inputs == {"events": second_events, "pileup": second_events}


def test_a_task_named_for_one_input_comes_before_the_tasks_of_upstream(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    events = _record_showered_events(job)
    second_events = _record_showered_events(job, tag="second")
    task = FakePairedSimulation(
        job, upstream=["shower-fake"], input_tasks={"pileup": "shower-fake-second"}
    )
    record = task.run()
    assert record.inputs == {
        "events": replace(events, format=None),
        "pileup": replace(second_events, format=None),
    }
    from_record = FakePairedSimulation.from_record(job, record)
    assert from_record.upstream == ()
    assert from_record.input_tasks == {
        "events": "shower-fake",
        "pileup": "shower-fake-second",
    }
    assert from_record.run() == record


def test_the_tasks_of_a_job_are_made_before_any_of_them_runs(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    simulation = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    assert not job.job_dir.exists()
    for task in (generation, shower, simulation):
        assert task.run().is_done
    assert shower.upstream == simulation.upstream == ()


def test_a_simulation_refuses_a_missing_shower_before_a_missing_card(
    production: MCProduction, tmp_path: Path
) -> None:
    simulation = DelphesSimulation(
        production.job("HToBB", 1),
        input_paths={DETECTOR_CARD_INPUT: tmp_path / "missing.tcl"},
    )
    with pytest.raises(ValueError, match="Run a shower task first"):
        simulation.prepare()


def test_a_kept_task_without_an_upstream_input_reads_its_record_once(
    production: MCProduction, mg5_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    read_names = []
    get_task_record = Job.get_task_record

    def counted_get_task_record(
        self: Job, name: str, **options: bool
    ) -> TaskRecord | None:
        read_names.append(name)
        return get_task_record(self, name, **options)

    monkeypatch.setattr(Job, "get_task_record", counted_get_task_record)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    assert read_names == ["generate-madgraph"]


def test_simulate_needs_a_finished_shower_stage(
    production: MCProduction,
    delphes_root_path: Path,
    assert_task_left_out: Callable[[Job, str, Path], None],
) -> None:
    job = production.job("HToBB", 1)
    with pytest.raises(ValueError, match="Run a shower task first"):
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    assert_task_left_out(job, "simulate-delphes", job.job_dir / "simulate-delphes")


def _run_all(
    job: Job, mg5_path: Path, delphes_pythia8_path: Path, delphes_root_path: Path
) -> tuple[TaskRecord, TaskRecord, TaskRecord]:
    return (
        MadGraphGeneration(
            job, n_events=10, program_paths={"madgraph": mg5_path}
        ).run(),
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(),
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run(),
    )


def test_only_the_shower_supplies_a_source_to_the_simulation(
    production: MCProduction, delphes_pythia8_path: Path, delphes_root_path: Path
) -> None:
    job = production.job("HToBB", 1)
    _record_generated_events(job, 10)
    shower = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path})
    showered = shower.run()
    simulation = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    simulation.run()

    assert simulation.inputs.keys() == {EVENTS_INPUT, DETECTOR_CARD_INPUT}
    assert simulation.input_sources.keys() == {EVENTS_INPUT}
    source = simulation.input_sources[EVENTS_INPUT]
    assert isinstance(source.task, PythiaShower)
    assert source.record == showered
    assert source.record.inputs[EVENTS_INPUT].path.is_absolute()
    assert source.record.outputs[EVENTS_OUTPUT].path.is_absolute()


def test_a_stage_run_again_with_the_same_events_keeps_the_stages_after_it(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    _, showered, simulated = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run(
        force=True
    )
    assert (
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
        == showered
    )
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(force=True)
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )


def test_a_stage_whose_input_events_changed_is_refused_unless_forced(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    generated, showered, _ = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run(
        force=True
    )
    generation = job.tasks("generate")[0].require_done()
    lhe_fingerprint = generation.outputs[EVENTS_OUTPUT].fingerprint
    assert lhe_fingerprint != generated.result.outputs[EVENTS_OUTPUT].fingerprint
    with pytest.raises(ValueError, match="fingerprint of events: expected lhe-v2:"):
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    forced = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(
        force=True
    )
    assert forced.input_fingerprints == {EVENTS_INPUT: lhe_fingerprint}
    root_fingerprint = forced.result.outputs[EVENTS_OUTPUT].fingerprint
    assert root_fingerprint != showered.result.outputs[EVENTS_OUTPUT].fingerprint
    with pytest.raises(
        ValueError, match="fingerprint of events: expected delphes_root-v1:"
    ):
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    forced = DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run(
        force=True
    )
    assert forced.input_fingerprints[EVENTS_INPUT] == root_fingerprint


def test_an_accepted_input_keeps_a_stage_and_the_stages_after_it(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    _, showered, simulated = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run(
        force=True
    )
    generation = job.tasks("generate")[0].require_done()
    lhe_fingerprint = generation.outputs[EVENTS_OUTPUT].fingerprint
    accepted_record = PythiaShower(
        job, program_paths={"pythia": delphes_pythia8_path}
    ).run(accept_input=True)
    accepted = accepted_record.accepted[EVENTS_INPUT]
    assert accepted.fingerprint == lhe_fingerprint
    assert accepted_record.parameters == showered.parameters
    assert accepted_record.input_fingerprints == showered.input_fingerprints
    assert accepted_record.runs == showered.runs
    assert (
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
        == accepted_record
    )
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run(
            accept_input=True
        )
        == simulated
    )
    with pytest.raises(ValueError, match="cannot both be set"):
        PythiaShower(job).run(force=True, accept_input=True)
    with pytest.raises(ValueError, match="cannot both be set"):
        DelphesSimulation(job).run(accept_input=True, force=True)


def test_a_stage_that_reads_an_out_of_date_stage_names_that_stage_first(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    _, showered, simulated = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    regenerated = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    ).run(force=True)
    refusal = (
        f"The shower-pythia task of {job.job_dir} is out of date: it read events "
        f'with fingerprint "{showered.input_fingerprints[EVENTS_INPUT]}", but '
        "generate-madgraph now holds events with fingerprint "
        f'"{regenerated.result.outputs[EVENTS_OUTPUT].fingerprint}"; run omphjc '
        "shower pythia first, with --accept-input to keep its result or with "
        "--force to replace it"
    )
    for options in ({}, {"accept_input": True}, {"force": True}):
        with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
            DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run(
                **options
            )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PythiaShower(job).require_done()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(
        accept_input=True
    )
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )


def test_a_kept_result_is_checked_against_the_upstream_task_that_it_read(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    first = MadGraphGeneration(
        job, tag="first", n_events=10, program_paths={"madgraph": mg5_path}
    )
    first.run()
    showered = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    assert showered.inputs[EVENTS_INPUT].task == first.name

    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    second = MadGraphGeneration(
        job, tag="second", n_events=10, program_paths={"madgraph": mg5_path}
    )
    second_events = second.run().outputs[EVENTS_OUTPUT]
    assert second_events.fingerprint != showered.inputs[EVENTS_INPUT].fingerprint

    shower = PythiaShower(job, upstream=[second.name])
    assert shower.require_done() == showered
    shower.prepare()
    assert shower.inputs[EVENTS_INPUT].task == second.name
    assert shower.inputs[EVENTS_INPUT].fingerprint == second_events.fingerprint

    monkeypatch.setenv("FAKE_MG5_EVENTS", "3")
    first.run(force=True)
    with pytest.raises(ValueError, match=f"{first.name} now holds events"):
        shower.require_done()


def test_a_kept_result_is_checked_without_the_records_of_other_tasks(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    generated, showered, simulated = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    other = DelphesSimulation(
        job, tag="other", program_paths={"delphes": delphes_root_path}
    )
    other.run()
    other.record_path.write_text("{")
    misfit_path = MadGraphGeneration(job, tag="misfit", n_events=10).record_path
    generated_path = job.task_dir(generated.identity) / TaskRecord.file_name
    misfit = json.loads(generated_path.read_text())
    misfit["identity"]["tag"] = "misfit"
    misfit["run_options"]["unknown_setting"] = 1
    misfit_path.parent.mkdir()
    misfit_path.write_text(json.dumps(misfit))
    simulation = DelphesSimulation(
        job,
        upstream=[showered.identity.name],
        program_paths={"delphes": delphes_root_path},
    )
    assert simulation.run() == simulated
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )
    assert simulation.run(force=True).latest_run.status is RunStatus.DONE


def test_a_kept_result_skips_an_input_that_names_no_other_task(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    recorded = _record_showered_events(job)
    shower = FakeShower(job)
    declaration = UpstreamInput(task=FakeShower, name=EVENTS_OUTPUT)
    for task_name in (shower.name, None):
        input_file = replace(recorded, task=task_name)
        assert (
            declaration.current_fingerprint(
                EVENTS_INPUT, shower, input_file, shower.job.records()
            )
            is None
        )


def test_a_kept_result_skips_a_task_of_another_stage_before_finding_its_class(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    other = TaskIdentity("study", "unregistered")
    record_path = job.task_dir(other) / TaskRecord.file_name
    record_path.parent.mkdir(parents=True)
    _record(other, {}, {}, (_run("done"),), RunResult()).write(record_path)
    reader = FakeSimulation(job, upstream=[TASK_FAKE_SHOWER.name])
    recorded = TaskFile(task=other.name, path=record_path.parent / "events.dat")
    declaration = reader.requires[EVENTS_INPUT]
    assert (
        declaration.current_fingerprint(
            EVENTS_INPUT, reader, recorded, reader.job.records()
        )
        is None
    )


def test_a_kept_result_reads_the_record_of_its_upstream_task_once(
    production: MCProduction, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = production.job("HToBB", 1)
    recorded = _record_showered_events(job)
    reader = FakeSimulation(job)
    declaration = reader.requires[EVENTS_INPUT]
    read = TaskRecord.read

    def read_then_remove(path: Path, *, required: bool = True) -> TaskRecord:
        record = read(path)
        path.unlink()
        return record

    monkeypatch.setattr(TaskRecord, "read", staticmethod(read_then_remove))
    current = declaration.current_fingerprint(
        EVENTS_INPUT, reader, recorded, reader.job.records()
    )
    assert current is not None
    assert current.fingerprint == recorded.fingerprint


def test_a_kept_result_skips_a_missing_upstream_task_and_refuses_its_unreadable_record(
    production: MCProduction,
) -> None:
    job = production.job("HToBB", 1)
    record_path = job.task_dir(TASK_FAKE_SHOWER) / TaskRecord.file_name
    recorded = TaskFile(
        task=TASK_FAKE_SHOWER.name,
        path=record_path.parent / "events.dat",
        output=EVENTS_OUTPUT,
    )
    reader = FakeSimulation(job, upstream=[TASK_FAKE_SHOWER.name])
    declaration = reader.requires[EVENTS_INPUT]
    assert (
        declaration.current_fingerprint(
            EVENTS_INPUT, reader, recorded, reader.job.records()
        )
        is None
    )
    record_path.parent.mkdir(parents=True)
    record_path.write_text("{")
    with pytest.raises(FileReadError) as refusal:
        declaration.current_fingerprint(
            EVENTS_INPUT, reader, recorded, reader.job.records()
        )
    assert refusal.value.path == record_path


def test_a_kept_result_refuses_a_failed_upstream_task_whose_record_it_cannot_read(
    production: MCProduction, mg5_path: Path, delphes_pythia8_path: Path
) -> None:
    job = production.job("HToBB", 1)
    generation = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    )
    generation.run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    written = json.loads(generation.record_path.read_text())
    written["runs"][-1].update(status=RunStatus.FAILED.value, message="failed")
    written["result"] = None
    for input_file in written["inputs"].values():
        input_file["base"] = "retired"
    generation.record_path.write_text(json.dumps(written))
    shower = PythiaShower(job, upstream=[generation.name])
    with pytest.raises(FileReadError, match="retired"):
        shower.require_done()


def test_a_changed_model_refuses_the_stages_after_its_generation(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    tmp_path: Path,
) -> None:
    job = production.job("HToWW4Q", 1)
    model_dir = tmp_path / "heft"
    shutil.copytree(
        model_directory(job.spec.madgraph, base_dir=job.spec.base_dir), model_dir
    )

    def generation() -> MadGraphGeneration:
        return MadGraphGeneration(
            job,
            n_events=10,
            input_paths={MODEL_INPUT: model_dir},
            program_paths={"madgraph": mg5_path},
        )

    generated = generation().run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    simulated = DelphesSimulation(
        job, program_paths={"delphes": delphes_root_path}
    ).run()
    (model_dir / "restrict_edited.dat").write_text("edited\n")
    refusal = (
        f"The generate-madgraph task of {job.job_dir} is out of date: it read "
        f'model with fingerprint "{generated.input_fingerprints[MODEL_INPUT]}", '
        f"but {model_dir} now has fingerprint "
        f'"{UFOModel.read(model_dir).fingerprint()}"; run omphjc generate madgraph first, '
        "with --accept-input to keep its result or with --force to replace it"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    generation().run(accept_input=True)
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )


def test_a_missing_upstream_output_leaves_the_stages_after_it_current(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    generated, _, simulated = _run_all(
        job, mg5_path, delphes_pythia8_path, delphes_root_path
    )
    generated.result.outputs[EVENTS_OUTPUT].path.unlink()
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
        == simulated
    )


def test_a_shower_whose_input_has_another_event_count_can_be_accepted(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    monkeypatch.setenv("FAKE_MG5_BANNER_EVENTS", "10")
    generated = MadGraphGeneration(
        job, n_events=10, program_paths={"madgraph": mg5_path}
    ).run()
    showered = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    first_fingerprint = generated.result.outputs[EVENTS_OUTPUT].fingerprint
    monkeypatch.setenv("FAKE_MG5_BANNER_EVENTS", "20")
    monkeypatch.setenv("FAKE_MG5_EVENTS", "2")
    regenerated = MadGraphGeneration(
        job, n_events=20, program_paths={"madgraph": mg5_path}
    ).run(force=True)
    events = regenerated.result.outputs[EVENTS_OUTPUT]
    assert regenerated.metadata["n_events"] == 20
    refusal = (
        "The current inputs are inconsistent with those of the existing "
        f"shower-pythia task in {job.job_dir} (shower-pythia/task.json):\n"
        f"  fingerprint of events: expected {first_fingerprint}, got "
        f"{events.fingerprint}\n"
        "Run this command again with --accept-input to keep its result for the "
        "current inputs, or with --force to replace it."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(refusal)}$"):
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    accepted = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(
        accept_input=True
    )
    assert accepted.runs == showered.runs
    assert accepted.parameters == showered.parameters


def test_a_kept_stage_reads_no_event_file(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    done = _run_all(job, mg5_path, delphes_pythia8_path, delphes_root_path)
    for task in job.tasks():
        event_path = task.require_done().outputs[EVENTS_OUTPUT].path
        event_path.write_bytes(bytes(event_path.stat().st_size))
    job = production.job("HToBB", 1)
    assert _run_all(job, mg5_path, delphes_pythia8_path, delphes_root_path) == done


def test_an_event_file_of_another_size_is_refused_by_its_stage_and_the_next(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    root_path = PythiaShower(job).require_done().outputs[EVENTS_OUTPUT].path
    recorded = root_path.stat().st_size
    root_path.write_bytes(root_path.read_bytes()[: recorded // 2])
    refused = re.escape(
        f"{root_path} holds {recorded // 2} bytes, not the {recorded} the "
        "shower-pythia task recorded; run omphjc shower pythia with --force to "
        "regenerate the file"
    )
    with pytest.raises(ValueError, match=refused):
        PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    with pytest.raises(ValueError, match=refused):
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run(force=True)
    assert (
        DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
        .run()
        .is_done
    )


def test_simulate_records_what_it_made_and_keeps_it(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    tmp_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    showered = PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    record = DelphesSimulation(job, program_paths={"delphes": delphes_root_path}).run()
    assert record.is_done
    card_input_path = job.spec.resolved_path("delphes.detector_card")
    assert record.inputs == {
        EVENTS_INPUT: showered.result.outputs[EVENTS_OUTPUT],
        DETECTOR_CARD_INPUT: _fingerprinted(None, None, card_input_path, DetectorCard),
    }
    assert record.parameters == {}
    card_path = job.job_dir / "simulate-delphes" / "delphes_card.tcl"
    assert record.outputs[SEEDED_CARD_OUTPUT] == _fingerprinted(
        "simulate-delphes", SEEDED_CARD_OUTPUT, card_path, DetectorCard
    )
    assert set(record.outputs) == {EVENTS_OUTPUT, SEEDED_CARD_OUTPUT}
    assert record.metadata == {"n_events": 1}
    root_path = job.job_dir / "simulate-delphes" / "delphes.root"
    assert root_path.is_file()
    assert record.result.outputs[EVENTS_OUTPUT] == _fingerprinted(
        "simulate-delphes", EVENTS_OUTPUT, root_path, DelphesROOTFile
    )
    card = (job.job_dir / "simulate-delphes" / "delphes_card.tcl").read_text()
    assert card == card_input_path.read_text() + "\nset RandomSeed 10000001\n"
    log = DelphesSimulation(job).log_path(record.latest_run.run_id).read_text()
    assert f"** Reading {job.job_dir / 'shower-pythia' / 'particles.root'}" in log
    assert [line for line in log.splitlines() if line.startswith("$ ")] == [
        f"$ {delphes_root_path} delphes_card.tcl delphes.root "
        f"{job.job_dir / 'shower-pythia' / 'particles.root'}"
    ]
    stamp = read_stamp(job.job_dir / "simulate-delphes")
    assert stamp is not None and stamp.owner == "simulate-delphes"
    assert stamp.details == {"process": "HToBB"}
    assert set(stamp.artifacts) == {"delphes_card.tcl", "delphes.root"}

    reopened_job = production.job("HToBB", 1)
    assert (
        DelphesSimulation(
            reopened_job, program_paths={"delphes": delphes_root_path}
        ).run()
        == record
    )
    other = tmp_path / "other.tcl"
    other.write_text("set ExecutionPath {\n  TreeWriter\n}\n")
    with_other = DelphesSimulation(
        job,
        program_paths={"delphes": delphes_root_path},
        input_paths={DETECTOR_CARD_INPUT: other},
    )
    with pytest.raises(
        ValueError, match="fingerprint of detector_card: expected delphes_card-v1:"
    ):
        with_other.run()
    forced = with_other.run(force=True)
    assert forced.is_done
    assert forced.inputs[DETECTOR_CARD_INPUT] == _fingerprinted(
        None, None, other, DetectorCard
    )
    assert forced.run_options["input_paths"] == {DETECTOR_CARD_INPUT: str(other)}
    assert (
        (job.job_dir / "simulate-delphes" / "delphes_card.tcl")
        .read_text()
        .startswith(other.read_text())
    )
    other.write_text("# The same card, with a comment.\n" + other.read_text())
    assert with_other.run() == forced
    from_record = job.get_task("simulate-delphes")
    assert from_record.input_tasks == {EVENTS_INPUT: "shower-pythia"}
    assert from_record == replace(with_other, input_tasks=from_record.input_tasks)


@pytest.mark.parametrize(
    ("failure", "error_class", "message"),
    [
        (
            "exit",
            ProgramError,
            "DelphesROOT failed: DelphesROOT exited with status 1",
        ),
        ("silent", FileNotFoundError, "did not make its output events"),
    ],
    ids=["exit-status", "no-output"],
)
def test_simulate_records_a_failed_run_of_delphes_root(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    error_class: type[Exception],
    message: str,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    task = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    monkeypatch.setenv("FAKE_DROOT_FAIL", failure)
    with pytest.raises(error_class, match=re.escape(message)):
        task.run()
    record = task.record
    assert record is not None and record.latest_run.status is RunStatus.FAILED
    monkeypatch.delenv("FAKE_DROOT_FAIL")
    assert task.run().is_done


def test_simulate_refuses_a_directory_that_delphes_root_leaves_at_its_output(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    task = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    monkeypatch.setenv("FAKE_DROOT_FAIL", "directory")
    events_path = task.outputs[EVENTS_OUTPUT].path
    with pytest.raises(UnreadableFileError) as refusal:
        task.run()
    assert str(refusal.value) == f"{events_path} is a directory"
    record = task.record
    assert record is not None and record.latest_run.status is RunStatus.FAILED


def test_simulate_refuses_an_output_that_uproot_cannot_read(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    task = DelphesSimulation(job, program_paths={"delphes": delphes_root_path})
    monkeypatch.setenv("FAKE_DROOT_FAIL", "truncate")
    message = f"{task.outputs[EVENTS_OUTPUT].path} is not a valid ROOT file: "
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}"):
        task.run()
    record = task.record
    assert record is not None and record.latest_run.status is RunStatus.FAILED


# A detector card may leave out branches of the generator record, which the
# count does not read.
@pytest.mark.parametrize("omit", [(), ("Particle.Charge",)])
def test_simulate_counts_the_events_of_its_output(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
    omit: tuple[str, ...],
) -> None:
    job = production.job("HToBB", 1)
    MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}).run()
    PythiaShower(job, program_paths={"pythia": delphes_pythia8_path}).run()
    showered = PythiaShower(job).require_done().outputs[EVENTS_OUTPUT]
    # The fake DelphesROOT copies its input, so the simulated file holds three
    # events while the shower stage recorded one.
    pids = ak.Array([[2212, 211], [2212], [211, 211, 22]])
    write_delphes_file(showered.path, {"PID": pids}, omit=omit)
    # The shower stage is recorded with the size of the file put in its place.
    record = PythiaShower(job).record
    assert record is not None
    record.result.outputs[EVENTS_OUTPUT] = replace(
        showered, n_bytes=showered.path.stat().st_size
    )
    shower = PythiaShower(job)
    record.relative_to(shower.base_dirs).write(shower.record_path)
    simulated = DelphesSimulation(
        job, program_paths={"delphes": delphes_root_path}
    ).run()
    assert record.metadata["n_events"] == 1
    assert simulated.metadata["n_events"] == 3


def test_a_forced_rerun_of_each_program_leaves_the_record_of_its_task(
    production: MCProduction,
    mg5_path: Path,
    delphes_pythia8_path: Path,
    delphes_root_path: Path,
) -> None:
    job = production.job("HToBB", 1)
    # Made before any of them ran, so the tasks they read are named.
    tasks: list[Task] = [
        MadGraphGeneration(job, n_events=10, program_paths={"madgraph": mg5_path}),
        PythiaShower(
            job,
            upstream=["generate-madgraph"],
            program_paths={"pythia": delphes_pythia8_path},
        ),
        DelphesSimulation(
            job,
            upstream=["shower-pythia"],
            program_paths={"delphes": delphes_root_path},
        ),
    ]
    for task in tasks:
        task.run()
        record = task.run(force=True)
        assert record.latest_run.set_aside is None
        assert task.record == record
        stamp = read_stamp(task.task_dir)
        assert stamp is not None and "task.json" not in stamp.artifacts
