"""Local fixture checks. Run python -m scripts.verify_archives /path/to/TestArchive."""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
from pathlib import Path
import struct
import tempfile

from metrology_app.archive_builder import ArchiveError, load_template, read_archive, write_archive
from metrology_app.archive_multi import load_multi_template


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def check(condition, reason):
    if not condition:
        raise ArchiveError(reason)


def verify(path, work):
    source = read_archive(path)
    n, c = source.sample_count, source.channel_count
    target = work / "copy.xar"
    source.save_as(target)
    check(digest(target) == digest(path), "unchanged copy differs")

    entries = source.entries()
    first = entries[0]
    first.parameters = (None if first.parameters[0] is not None else 1.0, *first.parameters[1:])
    entries[-1].test_flag = 1 - entries[-1].test_flag
    source.save_as(target, entries=entries, split=True)

    # Independently check the unchanged measurement bytes and locate the
    # flags from EOF, without calling the production forward decoder.
    with target.open("rb") as out, path.open("rb") as original:
        split_pos = source.layout.ref_offset
        check(split_pos == read_archive(target).layout.ref_offset, "REF boundary moved")
        remaining = split_pos
        changes = []
        while remaining:
            size = min(remaining, 1024 * 1024)
            a, b = original.read(size), out.read(size)
            if a != b:
                changes.extend(split_pos - remaining + i for i in range(size) if a[i] != b[i])
            remaining -= size
        check(len(changes) == int(source.split_state == 1), "changed measurement data")
        if changes:
            out.seek(changes[0])
            original.seek(changes[0])
            check(original.read(8) == struct.pack("<Q", 1) and out.read(8) == struct.pack("<Q", 3),
                  "unexpected change outside REF")
        out.seek(-192 - n * 2 - 8, 2)
        check(out.read(8) == struct.pack("<Q", n), "flag count")
        check(out.read(n) == bytes(e.test_flag for e in entries), "flags differ")

    # Exercise new-file generation independently of imported opaque settings.
    fresh = [replace(e, sample_metadata=b"", separator=b"", split_extra=0) for e in entries]
    write_archive(target, fresh, load_multi_template() if c > 1 else load_template(),
                  parameter_names=source.columns, split=True, jp_version=source.jp_version)
    new = read_archive(target)
    check(new.jp_version == source.jp_version, "wrong JP version for fresh archive")
    check(new.sample_count == n and new.channel_count == c, "missing spectra")
    check([r.parameters for r in new.samples] == [e.parameters for e in entries], "REF values")
    check([(r.instrument, r.aoi, r.azi) for r in source.records] ==
          [(r.instrument, r.aoi, r.azi) for r in new.records], "angle order")
    print(f"OK  {path.name}  {source.jp_version}  v{source.layout.header.version}  "
          f"{n} × {c}  {len(source.columns)} REF")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    source = parser.parse_args().source
    paths = [source] if source.is_file() else sorted(p for p in source.rglob("*")
                                                     if p.is_file() and p.suffix.lower() == ".xar")
    if not paths:
        parser.error("No archives found")
    for path in paths:
        with tempfile.TemporaryDirectory() as tmp:
            verify(path, Path(tmp))
    print(f"Verified {len(paths)} archive(s)")


if __name__ == "__main__":
    main()
