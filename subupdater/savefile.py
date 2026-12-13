"""Safely replace a save file in place (`update --apply`)."""

from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from subupdater.container import check_entry_name
from subupdater.errors import MergeError

_TIMEOUT_SECONDS = 15


def sha256_of(data: bytes) -> str:
    """Return the hex sha256 of some bytes."""
    return hashlib.sha256(data).hexdigest()


def game_running() -> bool | None:
    """Return whether Barotrauma is running here: True, False, or None when unknown.

    Unknown when the process list cannot be read: `tasklist` / `pgrep` missing,
    timing out, refused, or exiting with an error.
    """
    windows = sys.platform == "win32"
    command = (
        ["tasklist", "/FI", "IMAGENAME eq Barotrauma.exe", "/NH"]
        if windows
        else ["pgrep", "-x", "Barotrauma"]
    )
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if windows:
        if result.returncode != 0:
            return None
        return "barotrauma.exe" in result.stdout.lower()
    if result.returncode in (0, 1):  # pgrep: 0 found, 1 none found
        return result.returncode == 0
    return None


def backup_path(save: Path, now: datetime.datetime | None = None) -> Path:
    """Return the backup path for a save: `<stem>.before-sub-update-<time>.save`."""
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    return save.with_name(f"{save.stem}.before-sub-update-{stamp}.save")


def stored_base_path(save: Path, entry_name: str) -> Path:
    """Return where the next base for a save entry is stored.

    Raises:
        UsageError: The entry name could escape the folder.
    """
    return save.parent / f"{save.stem}.subupdater" / check_entry_name(entry_name)


def backup(save: Path) -> Path:
    """Copy the save to its timestamped backup path and return that path."""
    target = backup_path(save)
    shutil.copy2(save, target)
    return target


def apply(save: Path, original_hash: str, new_bytes: bytes, assume_closed: bool = False) -> Path:
    """Replace a save with new bytes, safely.

    Refuses while the game runs, backs the save up, re-checks that the save is
    unchanged since it was read, writes a temp file beside it, moves it into
    place and confirms the written hash.

    Args:
        save: The save file.
        original_hash: The sha256 of the save when it was read.
        new_bytes: The new save bytes.
        assume_closed: Go ahead when it cannot be told whether the game runs.

    Returns:
        The backup's path.

    Raises:
        MergeError: The game is running (or may be), the save changed, the
            backup or the write failed (an OSError, such as the game holding
            the file), or the write could not be confirmed.
    """
    running = game_running()
    if running:
        raise MergeError("Barotrauma is running; close the game before --apply")
    if running is None and not assume_closed:
        raise MergeError(
            "could not tell whether Barotrauma is running; close the game and pass "
            "--assume-closed to apply"
        )
    try:
        saved = backup(save)
    except OSError as err:
        raise MergeError(f"could not back up {save}: {err}; nothing written") from err
    try:
        if sha256_of(save.read_bytes()) != original_hash:
            raise MergeError("the save changed since it was read; nothing written")
        _replace(save, new_bytes)
        written = save.read_bytes()
    except OSError as err:
        raise MergeError(
            f"could not write {save}: {err}. Close the game (or whatever holds the file) and "
            f"try again; if the save is damaged, restore it from the backup {saved}"
        ) from err
    if sha256_of(written) != sha256_of(new_bytes):
        raise MergeError(f"the written save does not match; restore it from {saved}")
    return saved


def _replace(save: Path, new_bytes: bytes) -> None:
    """Write new bytes to a temp file beside the save and move it into place."""
    fd, tmp_name = tempfile.mkstemp(dir=save.parent, prefix=f".{save.stem}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, save)
    finally:
        if tmp.exists():
            tmp.unlink()


def store_base(save: Path, entry_name: str, new_sub_bytes: bytes) -> Path:
    """Store the new design as the next base for this save entry."""
    target = stored_base_path(save, entry_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(new_sub_bytes)
    return target
