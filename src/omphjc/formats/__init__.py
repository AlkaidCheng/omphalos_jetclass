"""The formats of the files that the tools read and write.

Each file format has one class, and every such class is a
:class:`~omphjc.formats.file_content.FileContent`. An object of the class holds
the content of one file after parsing. The object of a card or of a file of
settings does not hold the location of the file, so the same class also holds
content that is stored inside another file, such as a card in the header of an
event file.

An event file is too large to keep in memory. Its class holds a hash of the
events in their place, as :class:`omphjc.tools.madgraph.lhe_file.LHEFile` does,
or keeps the path of the file and reads the events when they are asked for, as
:class:`omphjc.root_files.ROOTFile` does.

A class states how its format is read and how the content is written down as
plain values, its content record. The content record holds what the program
that reads the file gets from it. A format that parses its file leaves out the
layout and the comments, while the hash of a binary file, or of the events of
an LHE file, covers every byte. Two files with equal content records have the
same fingerprint.

The package has one module per class:

- :mod:`omphjc.formats.file_content`: :class:`FileContent`, the base class of
  the formats.
- :mod:`omphjc.formats.card`: :class:`Card`, the base class of the cards that
  a tool's program reads, such as a run card.
- :mod:`omphjc.formats.input_card`: :class:`InputCard`, a card that can be
  compared with an official reference.
- :mod:`omphjc.formats.json_file` and :mod:`omphjc.formats.yaml_file`:
  :class:`JSONFile` and :class:`YAMLFile`, the parsed value of a file, so the
  layout, the comments and the order of the keys are not part of the content.
- :mod:`omphjc.formats.text_file`: :class:`TextFile`, the text of a file.
- :mod:`omphjc.formats.binary_file`: :class:`BinaryFile`, the SHA-256 hash of
  the bytes of a file in a format that omphjc does not parse, such as Parquet
  or HDF5.

The generic formats, JSON, YAML, text and binary, read a file that no tool's
class reads, so every file that a run records has a fingerprint.

The package exports these classes. The format of a tool's file lives with the
tool, such as :class:`omphjc.tools.madgraph.lhe_file.LHEFile`.
"""

from omphjc.formats.binary_file import BinaryFile
from omphjc.formats.card import Card
from omphjc.formats.file_content import FileContent
from omphjc.formats.input_card import InputCard
from omphjc.formats.json_file import JSONFile
from omphjc.formats.text_file import TextFile
from omphjc.formats.yaml_file import YAMLFile

__all__ = [
    "BinaryFile",
    "Card",
    "FileContent",
    "InputCard",
    "JSONFile",
    "TextFile",
    "YAMLFile",
]
