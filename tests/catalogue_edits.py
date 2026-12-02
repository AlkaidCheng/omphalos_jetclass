"""A copy of the package's configuration whose catalogue has one edit."""

from pathlib import Path

from omphjc.config_paths import export_config


def edited_catalogue(directory: Path, old: str, new: str) -> Path:
    """Export the package's configuration to `directory` with one edit of the catalogue.

    Return the path of the edited catalogue.
    """
    path = export_config(directory) / "jetclass.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path
