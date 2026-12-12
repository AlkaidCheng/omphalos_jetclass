import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import awkward as ak
import numpy as np
import pytest
import uproot
from delphes_records import (
    EVENT_DTYPES,
    PARTICLE_DTYPES,
    damage_first_basket,
    write_delphes_file,
)

from omphjc.events import ParticleEventFile
from omphjc.events.delphes_root import SPEED_OF_LIGHT_MM_PER_S, DelphesROOTFile
from omphjc.events.particles import FIELDS, build_record
from omphjc.events.stable_particles import StableParticleDefinition
from omphjc.exceptions import InvalidFileError

# Three events: K0S -> pi+ pi-, an empty event, and a photon with an electron.
PARTICLES = {
    "PID": ak.Array([[310, 211, -211], [], [22, 11]]),
    "Status": ak.Array([[2, 1, 1], [], [1, 1]]),
    "M1": ak.Array([[-1, 0, 0], [], [-1, -1]]),
    "D1": ak.Array([[1, -1, -1], [], [-1, -1]]),
    "D2": ak.Array([[2, -1, -1], [], [-1, -1]]),
    "Charge": ak.Array([[0, 1, -1], [], [0, -1]]),
    "Px": ak.Array([[1.0, 0.6, 0.4], [], [5.0, -5.0]]),
    "E": ak.Array([[2.0, 1.1, 0.9], [], [5.0, 5.0]]),
    "T": ak.Array([[1e-12, 2e-12, 3e-12], [], [0.0, 0.0]]),
}
EVENTS = {
    "Number": np.array([0, 2, 3]),
    "Weight": np.array([1.0, 0.5, 2.0]),
    "Scale": np.array([91.2, 100.0, 50.0]),
    "ProcessID": np.full(3, 9999),
    "ID1": np.array([21, 1, -2]),
}
# The GenParticle or HepMCEvent member each record field is read from.
MEMBER_OF_FIELD = {
    "event_number": "Number",
    "weight": "Weight",
    "scale": "Scale",
    "alpha_qcd": "AlphaQCD",
    "alpha_qed": "AlphaQED",
    "id1": "ID1",
    "id2": "ID2",
    "x1": "X1",
    "x2": "X2",
    "part_pid": "PID",
    "part_status": "Status",
    "part_m1": "M1",
    "part_m2": "M2",
    "part_d1": "D1",
    "part_d2": "D2",
    "part_charge": "Charge",
    "part_mass": "Mass",
    "part_px": "Px",
    "part_py": "Py",
    "part_pz": "Pz",
    "part_e": "E",
    "part_x": "X",
    "part_y": "Y",
    "part_z": "Z",
    "part_t": "T",
}


@pytest.fixture
def delphes_file(tmp_path: Path) -> DelphesROOTFile:
    path = tmp_path / "particles.root"
    write_delphes_file(path, PARTICLES, EVENTS)
    return DelphesROOTFile.read(path)


@pytest.fixture
def write_file(tmp_path: Path) -> Callable[..., DelphesROOTFile]:
    """Return a function that writes a Delphes file with the given changes."""

    def write(**changes: Any) -> DelphesROOTFile:
        path = tmp_path / "changed.root"
        particles = {**PARTICLES, **changes.pop("particles", {})}
        write_delphes_file(path, particles, EVENTS, **changes)
        return DelphesROOTFile.read(path)

    return write


def _random_file(
    path: Path, *, n_events: int, events_per_basket: int
) -> DelphesROOTFile:
    rng = np.random.default_rng(7)
    counts = rng.integers(0, 40, n_events)
    n = int(counts.sum())
    particles = {
        "PID": ak.unflatten(rng.integers(-300, 300, n), counts),
        "Status": ak.unflatten(np.ones(n, dtype=np.int64), counts),
        "Px": ak.unflatten(rng.normal(size=n), counts),
        "T": ak.unflatten(rng.normal(size=n) * 1e-12, counts),
    }
    write_delphes_file(path, particles, events_per_basket=events_per_basket)
    return DelphesROOTFile.read(path)


def test_the_record_has_the_schema_fields_in_order_and_dtypes(
    delphes_file: DelphesROOTFile,
) -> None:
    record = delphes_file.read_particles()
    assert record.fields == [field.name for field in FIELDS]
    for field in FIELDS:
        assert (
            ak.to_numpy(ak.flatten(record[field.name], axis=None)).dtype == field.dtype
        )
    assert ak.num(record["part_pid"], axis=1).tolist() == [3, 0, 2]
    assert record["part_pid"].tolist() == PARTICLES["PID"].tolist()
    assert record["event_number"].tolist() == [0, 2, 3]
    assert record["id1"].tolist() == [21, 1, -2]
    assert record["part_m2"].tolist() == [[-1, -1, -1], [], [-1, -1]]


def test_each_field_is_read_from_its_own_member(tmp_path: Path) -> None:
    counts = [3, 0, 2]
    n_particles = sum(counts)
    # Every member gets values of its own, so a field read from another differs.
    particles = {
        name: ak.unflatten(np.arange(n_particles) * 100 + k, counts)
        for k, name in enumerate(PARTICLE_DTYPES)
    }
    events = {
        name: np.arange(len(counts)) * 100 + k for k, name in enumerate(EVENT_DTYPES)
    }
    path = tmp_path / "distinct.root"
    write_delphes_file(path, particles, events)
    record = DelphesROOTFile.read(path).read_particles()
    for field, member in MEMBER_OF_FIELD.items():
        if field.startswith("part_"):
            expected = ak.to_numpy(ak.flatten(particles[member])).astype(np.float64)
            read = ak.to_numpy(ak.flatten(record[field])).astype(np.float64)
        else:
            expected = events[member].astype(np.float64)
            read = ak.to_numpy(record[field]).astype(np.float64)
        if field == "part_t":
            expected = expected * SPEED_OF_LIGHT_MM_PER_S
        np.testing.assert_allclose(read, expected, rtol=1e-5, err_msg=field)


def test_each_field_has_a_known_unit_and_a_description() -> None:
    assert {field.unit for field in FIELDS} <= {"", "GeV", "mm", "e"}
    assert all(field.description.endswith(".") for field in FIELDS)


def test_the_production_time_is_read_as_c_t_in_mm(
    delphes_file: DelphesROOTFile,
) -> None:
    times = ak.to_numpy(ak.flatten(delphes_file.read_particles()["part_t"]))
    stored = np.array([1e-12, 2e-12, 3e-12, 0.0, 0.0], dtype=np.float32)
    np.testing.assert_allclose(times, stored * SPEED_OF_LIGHT_MM_PER_S, rtol=1e-6)
    assert times[0] == pytest.approx(0.299792458, rel=1e-6)


def test_without_downcasting_the_stored_dtypes_are_kept(
    delphes_file: DelphesROOTFile,
) -> None:
    kept = delphes_file.read_particles(downcast=False)
    cast = delphes_file.read_particles()
    step = next(iter(delphes_file.iterate_particles(downcast=False)))
    for name in ("part_status", "part_charge"):
        assert ak.to_numpy(ak.flatten(kept[name])).dtype == np.int32
        assert ak.to_numpy(ak.flatten(step[name])).dtype == np.int32
        assert ak.to_numpy(ak.flatten(cast[name])).dtype == np.int16
        assert kept[name].tolist() == cast[name].tolist()
    np.testing.assert_array_equal(
        ak.to_numpy(ak.flatten(kept["part_t"])), ak.to_numpy(ak.flatten(cast["part_t"]))
    )


@pytest.mark.parametrize("value", [40000, -40000])
def test_a_value_outside_int16_is_refused_when_downcasting(
    write_file: Callable[..., DelphesROOTFile], value: int
) -> None:
    content = write_file(particles={"Status": ak.Array([[2, value, 1], [], [1, 1]])})
    with pytest.raises(
        ValueError,
        match=rf"part_status holds values from {min(value, 1)} to {max(value, 2)}",
    ):
        content.read_particles()
    assert content.read_particles(downcast=False)["part_status"][0, 1] == value


@pytest.mark.parametrize("value", [np.iinfo(np.int16).max, np.iinfo(np.int16).min])
def test_a_value_at_the_int16_limit_is_kept_when_downcasting(
    write_file: Callable[..., DelphesROOTFile], value: int
) -> None:
    content = write_file(particles={"Status": ak.Array([[2, value, 1], [], [1, 1]])})
    status = content.read_particles()["part_status"]
    assert ak.to_numpy(ak.flatten(status)).dtype == np.int16
    assert status[0, 1] == value


def test_a_charge_unknown_to_root_fits_the_downcast(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file(particles={"Charge": ak.Array([[0, -999, -1], [], [0, -1]])})
    assert content.read_particles()["part_charge"][0, 1] == -999


def test_the_event_index_counts_entries_from_the_file_start(
    delphes_file: DelphesROOTFile,
) -> None:
    assert delphes_file.read_particles()["event_index"].tolist() == [0, 1, 2]
    assert delphes_file.read_particles(entry_start=1)["event_index"].tolist() == [1, 2]
    part = delphes_file.read_particles(entry_start=1, entry_stop=2)
    assert part["event_index"].tolist() == [1]
    assert part["event_number"].tolist() == [2]
    kept = delphes_file.read_particles(downcast=False)
    assert ak.to_numpy(kept["event_index"]).dtype == np.int64


@pytest.mark.parametrize(("start", "stop"), [(-1, None), (0, 4)])
def test_a_range_outside_the_file_is_refused(
    delphes_file: DelphesROOTFile, start: int, stop: int | None
) -> None:
    with pytest.raises(ValueError, match="lie outside the 3 entries"):
        delphes_file.read_particles(entry_start=start, entry_stop=stop)


@pytest.mark.parametrize("step_size", [1, 2, 7, "1 kB", "1 GB"])
def test_the_steps_of_an_iteration_join_into_the_whole_record(
    tmp_path: Path, step_size: int | str
) -> None:
    content = _random_file(tmp_path / "random.root", n_events=50, events_per_basket=8)
    whole = content.read_particles()
    steps = list(content.iterate_particles(step_size=step_size))
    assert ak.concatenate(steps).tolist() == whole.tolist()
    if isinstance(step_size, int):
        assert [len(step) for step in steps] == [
            min(step_size, 50 - start) for start in range(0, 50, step_size)
        ]


def test_a_delphes_file_is_a_particle_event_file(
    delphes_file: DelphesROOTFile,
) -> None:
    assert isinstance(delphes_file, ParticleEventFile)


def test_the_definition_applies_to_the_record_a_reader_gives(
    delphes_file: DelphesROOTFile,
) -> None:
    definition = StableParticleDefinition(ctau_min_mm=10.0, ctau_mm={310: 26.844})
    for downcast in (True, False):
        record = delphes_file.read_particles(downcast=downcast)
        marked = definition.apply(record)
        assert marked["part_final"].tolist() == [[True, False, False], [], [True, True]]
        assert marked["part_promoted"].tolist() == [
            [True, False, False],
            [],
            [False] * 2,
        ]


def test_a_delphes_file_has_the_same_fingerprint_whatever_time_its_events_took(
    tmp_path: Path, delphes_file: DelphesROOTFile
) -> None:
    n_events = len(EVENTS["Number"])
    times = {"ReadTime": np.full(n_events, 7.25), "ProcTime": np.full(n_events, 0.5)}
    write_delphes_file(tmp_path / "slower.root", PARTICLES, {**EVENTS, **times})
    slower = DelphesROOTFile.read(tmp_path / "slower.root")
    assert delphes_file.fingerprint() == slower.fingerprint()
    assert delphes_file.fingerprint().startswith("delphes_root-v1:")
    assert "Event.Number" in delphes_file.leaves
    assert not {"Event.ReadTime", "Event.ProcTime"} & set(delphes_file.leaves)


def test_a_delphes_file_counts_the_entries_of_its_tree(
    delphes_file: DelphesROOTFile,
) -> None:
    assert DelphesROOTFile.read(delphes_file.path).n_events == len(EVENTS["Number"])


def test_a_missing_branch_is_named_when_the_particles_are_read(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file(omit=("Particle.Charge", "Event.Scale"))
    message = f'{content.path} lacks "Event.Scale", "Particle.Charge" in tree "Delphes"'
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        content.read_particles()
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        next(content.iterate_particles())
    assert content.n_events == len(EVENTS["Number"])


def test_a_file_with_the_branches_of_the_record_is_valid(
    delphes_file: DelphesROOTFile,
) -> None:
    delphes_file.validate()


def test_validation_names_the_missing_branches(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file(omit=("Particle.Charge", "Event.Scale"))
    message = f'{content.path} lacks "Event.Scale", "Particle.Charge" in tree "Delphes"'
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        content.validate()


def test_validation_reads_no_event(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file(event_entries=np.array([1, 2, 1]))
    content.validate()
    with pytest.raises(InvalidFileError, match='holds 2 entries of "Event" at entry 1'):
        content.read_particles()


def test_a_file_without_tree_delphes_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "other.root"
    with uproot.recreate(path) as file:
        file.mktree("Other", {"x": np.int32}).extend({"x": np.array([1])})
    message = f'{path} has no tree "Delphes"'
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        DelphesROOTFile.read(path)


def test_an_event_branch_without_one_entry_per_event_is_refused(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file(event_entries=np.array([1, 2, 1]))
    message = f'{content.path} holds 2 entries of "Event" at entry 1, not one per event'
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        content.read_particles()


def test_particles_that_uproot_cannot_read_are_refused(
    write_file: Callable[..., DelphesROOTFile],
) -> None:
    content = write_file()
    damage_first_basket(content.path, "Particle.PID")
    message = f"{content.path} is not a valid ROOT file: "
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}"):
        content.read_particles()
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}"):
        next(content.iterate_particles())


def test_a_record_holds_the_fields_it_is_given_in_the_schemas_order() -> None:
    record = build_record(
        {"part_pid": ak.Array([[211, 22]]), "event_index": ak.Array([0])},
        downcast=True,
    )
    assert record.fields == ["event_index", "part_pid"]
    assert record["part_pid"].tolist() == [[211, 22]]


def test_a_field_the_schema_does_not_know_is_refused() -> None:
    columns = {field.name: ak.Array([0]) for field in FIELDS[:2]}
    columns["extra"] = ak.Array([0])
    with pytest.raises(ValueError, match=r"no fields \['extra'\]"):
        build_record(columns, downcast=True)


def test_floats_are_downcast_as_they_are_and_integers_widened() -> None:
    record = build_record(
        {
            "part_px": ak.Array([[0.1, -2.5]]),
            "event_number": ak.values_astype(ak.Array([7]), np.int32),
        },
        downcast=True,
    )
    px = ak.to_numpy(ak.flatten(record["part_px"]))
    assert px.dtype == np.float32 and px.tolist() == [np.float32(0.1), -2.5]
    assert ak.to_numpy(record["event_number"]).dtype == np.int64


def test_a_cast_that_can_change_a_value_is_refused() -> None:
    with pytest.raises(ValueError, match="part_pid holds float64 values"):
        build_record({"part_pid": ak.Array([[211.5]])}, downcast=True)


def test_a_column_with_no_values_takes_the_schemas_dtype() -> None:
    record = build_record({"part_pid": ak.Array([[]])}, downcast=True)
    assert str(ak.type(record["part_pid"]).content) == "var * int32"
