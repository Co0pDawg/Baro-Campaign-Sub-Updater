"""Read and write the Barotrauma `.save` container.

A save is one gzip stream holding a sequence of entries. Each entry is an
int32 LE character count, the name in UTF-16LE, an int32 LE byte length and
then the bytes. `gamesession.xml` is plain XML; each `<name>.sub` entry is
itself gzip-compressed sub XML.
"""

from __future__ import annotations

import gzip
import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

from subupdater.errors import MergeError, UsageError

_MAX_NAME_CHARS = 255
_INT32 = struct.Struct("<i")
# Banning these also rules out absolute paths ("/x", "\\x", "C:x").
_UNSAFE_NAME_PARTS = ("..", "/", "\\", ":", "\0")


def check_entry_name(name: str) -> str:
    """Return a save entry name, or refuse one that could escape a folder when joined to it.

    Raises:
        UsageError: The name is empty or holds `..`, `/`, a backslash, `:` or NUL.
    """
    if not name or any(part in name for part in _UNSAFE_NAME_PARTS):
        raise UsageError(f"unsafe entry name in save: {name!r}")
    return name


@dataclass(frozen=True)
class SaveEntry:
    """One file stored in a save: its name, its raw header bytes and its data."""

    name: str
    header: bytes
    data: bytes

    @property
    def is_sub(self) -> bool:
        """Return True when the entry is a submarine file."""
        return self.name.endswith(".sub")


def read_save(raw: bytes) -> list[SaveEntry]:
    """Split a save file's bytes into its entries.

    Args:
        raw: The whole `.save` file, gzip-compressed.

    Returns:
        The entries in file order, each with its header kept verbatim.

    Raises:
        UsageError: The bytes are not a save container, it is empty, two
            entries share a name, or an entry name is unsafe.
    """
    try:
        stream = gzip.decompress(raw)
    except (OSError, EOFError, zlib.error) as err:
        raise UsageError(f"not a Barotrauma save (gzip): {err}") from err
    if not stream:
        raise UsageError("save is empty")
    entries: list[SaveEntry] = []
    names: set[str] = set()
    pos = 0
    while pos < len(stream):
        start = pos
        if pos + 4 > len(stream):
            raise UsageError("not a Barotrauma save: truncated entry header")
        (chars,) = _INT32.unpack_from(stream, pos)
        pos += 4
        if chars <= 0 or chars > _MAX_NAME_CHARS or pos + 2 * chars + 4 > len(stream):
            raise UsageError("not a Barotrauma save: bad entry name length")
        try:
            decoded = stream[pos : pos + 2 * chars].decode("utf-16-le")
        except UnicodeDecodeError as err:
            raise UsageError("not a Barotrauma save: bad entry name") from err
        name = check_entry_name(decoded)
        if name in names:
            raise UsageError(f"not a Barotrauma save: entry {name!r} appears twice")
        names.add(name)
        pos += 2 * chars
        header = stream[start:pos]
        (length,) = _INT32.unpack_from(stream, pos)
        pos += 4
        if length < 0 or pos + length > len(stream):
            raise UsageError(f"not a Barotrauma save: bad length for entry {name!r}")
        entries.append(SaveEntry(name=name, header=header, data=stream[pos : pos + length]))
        pos += length
    return entries


def write_save(entries: Sequence[SaveEntry]) -> bytes:
    """Serialize entries into a gzip-compressed save container.

    Args:
        entries: The entries in the order they should be written.

    Returns:
        The bytes of a `.save` file.
    """
    parts: list[bytes] = []
    for entry in entries:
        parts.append(entry.header)
        parts.append(_INT32.pack(len(entry.data)))
        parts.append(entry.data)
    return gzip.compress(b"".join(parts), mtime=0)


def replace_entry(entries: Sequence[SaveEntry], name: str, data: bytes) -> list[SaveEntry]:
    """Return a copy of the entries with one entry's data replaced.

    Args:
        entries: The save's entries.
        name: The entry to replace.
        data: Its new bytes.

    Returns:
        The new entry list; every other entry is the same object as before.

    Raises:
        UsageError: No entry has that name.
    """
    if not any(e.name == name for e in entries):
        raise UsageError(f"the save has no entry named {name!r}")
    return [SaveEntry(e.name, e.header, data) if e.name == name else e for e in entries]


def assert_others_identical(before: Sequence[SaveEntry], after_raw: bytes, changed: str) -> None:
    """Check that a rewritten save differs from the original only in one entry.

    Args:
        before: The original save's entries.
        after_raw: The rewritten save's bytes.
        changed: The name of the only entry allowed to differ.

    Raises:
        MergeError: Any other entry differs, or entries were added, lost or
            reordered.
    """
    after = read_save(after_raw)
    if [e.name for e in before] != [e.name for e in after]:
        raise MergeError("rewritten save has a different entry list")
    for old, new in zip(before, after, strict=True):
        if old.name == changed:
            continue
        if old.header != new.header or old.data != new.data:
            raise MergeError(f"entry {old.name!r} would change; refusing to write")
