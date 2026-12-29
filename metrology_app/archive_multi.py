"""Compatibility API for the bundled two-instrument profile."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .archive_builder import ArchiveError, build_archive_bytes

MULTI_TEMPLATE_FILENAME = "archive_template_multi.bin"
_MULTI_MAGIC = b"MWARCTPL"
_MULTI_VERSION = 2

@dataclass(frozen=True, slots=True)
class MultiTemplate:
    """Reference blocks of a two-channel archive."""

    record0: bytes
    record1: bytes
    tail: bytes
    channel_names: tuple[str, ...]
    channel_labels: tuple[str, ...]
    source: Path

    @property
    def channel_count(self) -> int:
        return len(self.channel_names)


def multi_template_path() -> Path:
    from .archive_builder import default_template_path

    return default_template_path().with_name(MULTI_TEMPLATE_FILENAME)


def load_multi_template(path: str | Path | None = None) -> MultiTemplate:
    source = Path(path) if path is not None else multi_template_path()
    try:
        blob = source.read_bytes()
    except OSError as error:
        raise ArchiveError(f"Cannot read the multi-channel template: {error}") from error
    if blob[:8] != _MULTI_MAGIC:
        raise ArchiveError(f"{source.name}: not a template file")
    version = struct.unpack_from("<I", blob, 8)[0]
    if version != _MULTI_VERSION:
        raise ArchiveError(f"{source.name}: unsupported template version {version}")
    offset = 12
    blocks = []
    for _ in range(3):
        size = struct.unpack_from("<I", blob, offset)[0]
        offset += 4
        blocks.append(blob[offset:offset + size])
        offset += size
    record0, record1, tail = blocks
    if len(record0) < 5441 or len(record1) != 80 or len(tail) < 512:
        raise ArchiveError(f"{source.name}: template blocks have unexpected sizes")

    from .archive_codec import Reader, read_header
    descriptors = read_header(Reader(record0)).descriptors
    return MultiTemplate(record0, record1, tail, tuple(d.family for d in descriptors),
                         tuple(d.label for d in descriptors), source)


def build_multi_archive_bytes(
    entries: Sequence,
    template: MultiTemplate,
    *,
    parameter_name: str | None = None,
    parameter_names: Sequence[str] | None = None,
    split: bool | None = None,
    jp_version: str | None = None,
) -> tuple[bytes, float]:
    data, _, mean = build_archive_bytes(entries, template, parameter_name=parameter_name,
                                        parameter_names=parameter_names, split=split,
                                        jp_version=jp_version)
    return data, mean
