"""JobSpecification, the record of a range of jobs that a project is to run."""

from typing import Any

from omphjc.projects.record_file import RecordFile
from omphjc.schema import Schema


class JobSpecification(Schema, RecordFile):
    """A range of job numbers of one process that a project is to run.

    A project keeps one file for each range that was specified
    (:meth:`omphjc.projects.MCProduction.specify_jobs`), and the jobs of a
    process are the job numbers of all its ranges together. A task of a job
    runs only when one of them holds the number of the job::

        {
          "schema": 1,
          "process": "HToBB",
          "first_job_id": 1,
          "last_job_id": 500
        }

    The record holds no seed, which follows from the job number, and no
    path, which the project gives (:meth:`omphjc.projects.MCProduction.job_dir`).

    Parameters
    ----------
    process : str
        The name of the process.
    first_job_id : int
        The first job number of the range, which is positive.
    last_job_id : int
        The last job number of the range, which is part of it.

    Raises
    ------
    ValueError
        If a value is not of the type of its field. If the first job number
        is not positive, or the last is smaller than the first.
    """

    process: str
    first_job_id: int
    last_job_id: int

    def validate(self) -> None:
        if self.first_job_id <= 0:
            raise ValueError(f"first_job_id must be positive, got {self.first_job_id}")
        if self.last_job_id < self.first_job_id:
            raise ValueError(
                f"last_job_id {self.last_job_id} is smaller than first_job_id "
                f"{self.first_job_id}"
            )

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "JobSpecification":
        """Return the specification that `record` describes."""
        return cls.from_dict(record)

    @property
    def job_ids(self) -> range:
        """The job numbers of the range."""
        return range(self.first_job_id, self.last_job_id + 1)
