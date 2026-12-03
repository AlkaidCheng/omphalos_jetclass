"""Event files: the formats that carry events between stages.

The package exports the file contracts only and imports no array library. The
rest is in these modules:

- :mod:`omphjc.events.delphes_root` holds the format of the ROOT file that
  Delphes writes, which gives the particle record.
- :mod:`omphjc.events.particles` holds the schema of the particle record.
- :mod:`omphjc.events.stable_particles` holds the stable-particle definition.
"""

from omphjc.events.formats import (
    EventFileContent,
    EventFileRecord,
    EventFormat,
    ParticleEventFile,
)

__all__ = [
    "EventFileContent",
    "EventFileRecord",
    "EventFormat",
    "ParticleEventFile",
]
